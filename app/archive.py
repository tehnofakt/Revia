import json
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from aiogram.types import BusinessMessagesDeleted, Message
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import repository as repo
from app.content import File, extract, restricted
from app.models import Attachment, Chat, Entry, Revision, State
from app.types import BITS, DAY, MEDIA_KINDS, ArchiveFilter, Kind
from app.workspace import MIB, Erase, Workspace, consented, stamp

Downloader = Callable[[File, int], Awaitable[tuple[bytes | None, str | None]]]
MAX_VERSIONS = 60


@dataclass(frozen=True)
class Notice:
    entry_id: int
    chat_id: int
    chat_label: str
    kind: Kind
    sent: int | None
    at: int
    quiet: bool
    unavailable: bool = False
    version_id: int | None = None


@dataclass(frozen=True)
class Hit:
    entry: Entry
    label: str
    snippet: str = ""
    version_id: int | None = None
    version_kind: Kind | None = None


@dataclass(frozen=True)
class Version:
    id: int
    at: int
    kind: Kind
    data: dict[str, Any]
    edited: bool
    has_file: bool


@dataclass(frozen=True)
class Record:
    entry: Entry
    label: str
    versions: list[Version]
    reply_id: int | None
    album: bool


@dataclass(frozen=True)
class ArchivedFile:
    kind: Kind
    filename: str
    raw: bytes


class Archive:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    async def _context(
        self,
        session: AsyncSession,
        connection: str | None,
        peer_id: int,
        chat_type: str,
    ) -> tuple[State, Chat] | None:
        ws = self.workspace
        if not connection or chat_type != "private" or peer_id <= 0 or peer_id == ws.settings.owner_id:
            return None
        state = await repo.state_of(session)
        if not state.connection_enabled or connection != await ws.connection_id(state):
            return None
        chat = await ws.peer_chat(session, peer_id)
        return (state, chat) if chat else None

    def _active(self, state: State, chat: Chat) -> bool:
        return (
            self.workspace.connection_checked
            and not self.workspace.storage_problem
            and not state.paused
            and chat.enabled
            and consented(chat)
            and not chat.timer_blocked
        )

    def _payload_scope(self, entry: Entry, update_id: int) -> str:
        return f"revision/{entry.message_key}/{update_id}"

    def _file_scope(self, entry: Entry, file_key: str) -> str:
        return f"media/{entry.message_key}/{file_key}"

    @staticmethod
    def _days(state: State, chat: Chat) -> int:
        return min(state.retention, chat.retention or state.retention)

    async def _timer(self, message: Message, update_id: int, sent: int, seconds: int) -> None:
        ws = self.workspace
        async with ws.sessions.begin() as session:
            context = await self._context(
                session,
                message.business_connection_id,
                message.chat.id,
                message.chat.type,
            )
            if not context:
                return
            _, chat = context
            if (sent, update_id) <= (chat.timer_at, chat.timer_update):
                return
            chat.timer_at, chat.timer_update = sent, update_id
            chat.timer_blocked = seconds > 0
            if chat.timer_blocked:
                chat.enabled = False
                chat.capture_after = stamp()
                chat.pending_erase = max(chat.pending_erase, Erase.ARCHIVE)
        if seconds > 0:
            await ws.finish_erasure()

    async def ingest(
        self,
        message: Message,
        update_id: int,
        edited: bool,
        download: Downloader,
    ) -> Notice | None:
        ws = self.workspace
        now, peer_id = stamp(), message.chat.id
        sent = int(message.date.timestamp())
        if message.message_auto_delete_timer_changed:
            await self._timer(
                message, update_id, sent, message.message_auto_delete_timer_changed.message_auto_delete_time
            )
            return None
        edit_date = message.edit_date if edited else None
        if edited and edit_date is None:
            return None
        at = int(edit_date.timestamp() if isinstance(edit_date, datetime) else edit_date or sent)
        async with ws.sessions.begin() as session:
            context = await self._context(
                session, message.business_connection_id, peer_id, message.chat.type
            )
            if context is None:
                return None
            state, chat = context
            if not self._active(state, chat):
                return None
            author = message.from_user
            if not author or author.is_bot or author.id not in {peer_id, ws.settings.owner_id}:
                return None
            if sent <= (chat.consent_at or 0) or sent + DAY * self._days(state, chat) <= now:
                return None
            message_key = ws.message_key(chat, message.message_id)
            entry = await session.scalar(
                select(Entry).where(
                    Entry.chat_id == chat.id,
                    Entry.message_key == message_key,
                )
            )
            if restricted(message):
                if entry is not None:
                    await ws.invalidate_backup()
                    await session.delete(entry)
                return None
            if entry is not None and entry.deleted_at is not None:
                return None
            floor = max(chat.capture_after, state.capture_after)
            if at <= floor or (sent <= floor and (not edited or entry is None)):
                return None
            content = extract(message, peer_id, ws.settings.owner_id)
            if content is None or not state.types & chat.types & BITS[content.kind]:
                return None
            if content.kind == Kind.SENSITIVE and (chat.sensitive_at is None or sent <= chat.sensitive_at):
                return None
            file = content.file
            data = content.data.copy()
            if file:
                data["filename"] = file.filename
            fingerprint = ws.vault.token(
                "revision-fingerprint",
                json.dumps(
                    [content.kind, data, file.identity if file else None],
                    sort_keys=True,
                    ensure_ascii=False,
                ),
            )
            latest = None
            if entry is not None:
                existing = select(Revision).where(Revision.entry_id == entry.id)
                duplicate = await session.scalar(existing.where(Revision.update_id == update_id))
                if duplicate:
                    return None
                latest = await session.scalar(
                    existing.order_by(Revision.at.desc(), Revision.update_id.desc())
                )
                before = await session.scalar(
                    existing.where(
                        or_(
                            Revision.at < at,
                            (Revision.at == at) & (Revision.update_id < update_id),
                        )
                    ).order_by(Revision.at.desc(), Revision.update_id.desc())
                )
                if before and before.fingerprint == fingerprint:
                    return None
                initial = await session.scalar(existing.where(Revision.is_edit.is_(False)).limit(1))
                if not edited and initial:
                    return None
                revision_count = await session.scalar(
                    select(func.count(Revision.id)).where(
                        Revision.entry_id == entry.id,
                    )
                )
                if revision_count is not None and revision_count >= MAX_VERSIONS:
                    return None
            else:
                if await repo.count_entries(session) >= ws.settings.max_records:
                    return None
                album = (
                    ws.vault.token("album", f"{chat.peer}/{message.media_group_id}")
                    if message.media_group_id
                    else None
                )
                entry = Entry(
                    chat_id=chat.id,
                    message_key=message_key,
                    album_key=album,
                    sent_at=sent,
                    seen_at=now,
                    kind=content.kind,
                )
            scope = self._payload_scope(entry, update_id)
            candidate = ws.vault.seal_json(data, scope)
            capacity = await ws.capacity(session)
            if capacity < len(candidate) + 128:
                return None
            if entry.id is None:
                session.add(entry)
                await session.flush()
            attachment = None
            if file:
                file_key = ws.vault.token("file", f"{entry.message_key}/{file.identity}")
                attachment = await session.scalar(
                    select(Attachment).where(
                        Attachment.entry_id == entry.id,
                        Attachment.file_key == file_key,
                    )
                )
                if attachment is None:
                    cap = min(ws.settings.max_file_mib * MIB, capacity - len(candidate) - 128)
                    raw, error = await download(file, cap)
                    if raw and len(raw) <= cap:
                        blob = ws.vault.seal(raw, self._file_scope(entry, file_key))
                        attachment = Attachment(
                            entry_id=entry.id, file_key=file_key, size=len(blob), data=blob
                        )
                        session.add(attachment)
                        await session.flush()
                    else:
                        data["file_status"] = error or "unavailable"
                        candidate = ws.vault.seal_json(data, scope)
            entry.seen_at = now
            if latest is None or (at, update_id) > (latest.at, latest.update_id):
                entry.kind = content.kind
            entry.edits += int(edited)
            revision = Revision(
                entry_id=entry.id,
                attachment_id=attachment.id if attachment else None,
                update_id=update_id,
                at=at,
                is_edit=edited,
                kind=content.kind,
                fingerprint=fingerprint,
                payload=candidate,
                size=len(candidate),
            )
            session.add(revision)
            state.last_event = now
            if edited and state.notify_edited and chat.notify:
                await session.flush()
                return Notice(
                    entry.id,
                    chat.id,
                    ws.label(chat),
                    content.kind,
                    sent,
                    at,
                    state.quiet,
                    version_id=revision.id,
                )
        return None

    async def deleted(self, update: BusinessMessagesDeleted) -> list[Notice]:
        ws, now = self.workspace, stamp()
        async with ws.sessions.begin() as session:
            context = await self._context(
                session, update.business_connection_id, update.chat.id, update.chat.type
            )
            if context is None:
                return []
            state, chat = context
            if not self._active(state, chat):
                return []
            ids = {message_id for message_id in update.message_ids if message_id > 0}
            if not ids:
                return []
            if await ws.disk_room() <= 0:
                return []
            slots = max(0, ws.settings.max_records - await repo.count_entries(session))
            known = {ws.message_key(chat, message_id) for message_id in ids}
            seen: list[Notice] = []
            changed = False
            # Stay under the SQLite bind variable limit for bulk deletions.
            keys = sorted(known)
            for offset in range(0, len(keys), 250):
                subset = keys[offset : offset + 250]
                entries = {
                    entry.message_key: entry
                    for entry in await session.scalars(
                        select(Entry).where(Entry.chat_id == chat.id, Entry.message_key.in_(subset)),
                    )
                }
                for key in subset:
                    entry = entries.get(key)
                    if entry is None:
                        if slots == 0:
                            continue
                        entry = Entry(chat_id=chat.id, message_key=key, seen_at=now, kind=Kind.UNKNOWN)
                        session.add(entry)
                        slots -= 1
                    elif entry.deleted_at is not None:
                        continue
                    elif entry.sent_at and entry.sent_at + DAY * self._days(state, chat) <= now:
                        continue
                    entry.deleted_at = now
                    changed = True
                    if state.notify_deleted and chat.notify:
                        await session.flush()
                        seen.append(
                            Notice(
                                entry.id,
                                chat.id,
                                ws.label(chat),
                                Kind(entry.kind),
                                entry.sent_at,
                                now,
                                state.quiet,
                                entry.sent_at is None,
                            )
                        )
            if changed:
                state.last_event = now
        return seen

    async def find(
        self,
        filters: ArchiveFilter,
        page: int,
        limit: int,
    ) -> tuple[list[Hit], bool]:
        ws = self.workspace
        results: list[Hit] = []
        offset = page * limit
        async with ws.sessions() as session:
            state = await repo.state_of(session)
            stmt = repo.filtered(state, stamp(), filters)
            kinds = (filters.kind,) if filters.kind else (MEDIA_KINDS if filters.media else None)
            if not filters.query:
                for entry, chat in await repo.page(session, stmt, offset, limit + 1):
                    match = None
                    if kinds:
                        match = (
                            await session.execute(
                                select(Revision.id, Revision.kind)
                                .where(Revision.entry_id == entry.id, Revision.kind.in_(kinds))
                                .order_by(Revision.at.desc(), Revision.update_id.desc())
                                .limit(1)
                            )
                        ).one_or_none()
                    results.append(
                        Hit(
                            entry,
                            ws.label(chat),
                            version_id=match.id if match else None,
                            version_kind=Kind(match.kind) if match else None,
                        )
                    )
                return results[:limit], len(results) > limit
            query = filters.query.casefold()
            async with aclosing(repo.matching_candidates(session, stmt, kinds)) as candidates:
                matched: set[int] = set()
                async for entry, chat, revision in candidates:
                    if entry.id in matched:
                        continue
                    data = ws.vault.json(revision.payload, self._payload_scope(entry, revision.update_id))
                    original = str(data.get("text", ""))
                    if query not in original.casefold():
                        continue
                    matched.add(entry.id)
                    if len(matched) <= offset:
                        continue
                    condensed = " ".join(original.split())
                    # The preview is kept short. Opening the version shows the complete source.
                    position = max(0, condensed.casefold().find(query) - 24)
                    excerpt = condensed[position : position + 130]
                    results.append(Hit(entry, ws.label(chat), excerpt, revision.id, Kind(revision.kind)))
                    if len(results) > limit:
                        break
        return results[:limit], len(results) > limit

    async def record(self, entry_id: int, version_id: int | None = None) -> Record | None:
        ws = self.workspace
        async with ws.sessions() as session:
            state = await repo.state_of(session)
            stmt = repo.visible(state, stamp())
            row = (await session.execute(stmt.where(Entry.id == entry_id))).one_or_none()
            if row is None:
                return None
            entry, chat = row
            versions = await session.scalars(
                select(Revision)
                .where(
                    Revision.entry_id == entry.id,
                )
                .order_by(Revision.at, Revision.update_id)
            )
            snapshots = [
                Version(
                    v.id,
                    v.at,
                    Kind(v.kind),
                    ws.vault.json(v.payload, self._payload_scope(entry, v.update_id)),
                    v.is_edit,
                    v.attachment_id is not None,
                )
                for v in versions
            ]
            selected = next(
                (v for v in snapshots if v.id == version_id), snapshots[-1] if snapshots else None
            )
            reply_id = None
            if selected and (reply := selected.data.get("reply")):
                reply_id = await session.scalar(
                    stmt.with_only_columns(Entry.id).where(
                        Entry.chat_id == chat.id,
                        Entry.message_key == ws.message_key(chat, int(reply)),
                    )
                )
            return Record(entry, ws.label(chat), snapshots, reply_id, entry.album_key is not None)

    async def album(self, entry_id: int, page: int, limit: int) -> tuple[list[Hit], bool]:
        ws = self.workspace
        async with ws.sessions() as session:
            state = await repo.state_of(session)
            stmt = repo.visible(state, stamp())
            origin = (await session.execute(stmt.where(Entry.id == entry_id))).one_or_none()
            if origin is None or not origin[0].album_key:
                return [], False
            entry, _ = origin
            related = stmt.where(Entry.chat_id == entry.chat_id, Entry.album_key == entry.album_key)
            rows = await repo.page(session, related.order_by(Entry.id), page * limit, limit + 1)
            return [Hit(e, ws.label(c)) for e, c in rows[:limit]], len(rows) > limit

    async def file(self, entry_id: int, version_id: int) -> ArchivedFile | None:
        ws = self.workspace
        async with ws.sessions() as session:
            state = await repo.state_of(session)
            row = (
                await session.execute(repo.visible(state, stamp()).where(Entry.id == entry_id))
            ).one_or_none()
            if row is None:
                return None
            entry, _ = row
            version = await session.get(Revision, version_id)
            if version is None or version.entry_id != entry.id or not version.attachment_id:
                return None
            result = (
                await session.execute(
                    select(Attachment.file_key, Attachment.data).where(
                        Attachment.id == version.attachment_id,
                        Attachment.entry_id == entry.id,
                    ),
                )
            ).one_or_none()
            if result is None:
                return None
            data = ws.vault.json(version.payload, self._payload_scope(entry, version.update_id))
            raw = ws.vault.open(result[1], self._file_scope(entry, result[0]))
            return ArchivedFile(Kind(version.kind), str(data.get("filename", "revia.bin")), raw)
