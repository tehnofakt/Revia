import asyncio
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any, cast

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import GetFile
from aiogram.methods.base import TelegramMethod, TelegramType
from aiogram.types import File as TelegramFile
from sqlalchemy import func, select

from app import repository as repo
from app.archive import Archive
from app.content import File, download
from app.db import database
from app.models import Attachment, Entry, Revision
from app.types import DAY, ArchiveFilter, Kind
from app.workspace import ChatCommand, Problem, Workspace
from scripts.manage import backup, restore
from tests.conftest import OUTSIDER, PEER, TOKEN, Harness
from tests.helpers import accepted, business, connected, connection, deletion, no_media


async def test_connection_lifecycle(qa: Harness) -> None:
    ws = qa.workspace
    assert (await ws.set_connection(connection(qa.now, owner=OUTSIDER), 1)) == (False, False)
    assert not ws.connection_view(await ws.state()).active
    assert (await ws.set_connection(connection(qa.now), 3)) == (True, False)
    assert ws.connection_view(await ws.state()).active
    rights_changed = connection(qa.now, rights={"can_reply": True, "can_read_messages": True})
    assert (await ws.set_connection(rights_changed, 5))[0]
    assert ws.connection_view(await ws.state()).other_rights == 2
    assert not (await ws.set_connection(connection(qa.now), 4))[0]
    assert (await ws.set_connection(connection(qa.now, active=False), 6)) == (True, True)
    assert not ws.connection_view(await ws.state()).active
    qa.advance()
    reconnected = connection(qa.now, id="replacement")
    assert (await ws.set_connection(reconnected, 7))[0]
    assert not (await ws.set_connection(connection(qa.now - 2, active=False), 8))[0]
    assert ws.connection_view(await ws.state()).active


async def test_consent_then_archive_edit_delete_and_search(qa: Harness) -> None:
    await connected(qa)
    ws, arc = qa.workspace, qa.archive
    chat = await accepted(qa)
    await ws.toggle_notice("deleted")
    await ws.toggle_notice("edited")
    sent = qa.now
    source = "Первая версия «важной строки»"
    original = business(sent, 1, text=source, entities=[{"type": "bold", "offset": 0, "length": 6}])
    await arc.ingest(original, 11, False, no_media)
    await arc.ingest(original, 11, False, no_media)
    qa.advance()
    edit = business(sent, 1, text="Вторая версия", edit_date=qa.now)
    notice = await arc.ingest(edit, 12, True, no_media)
    assert notice and notice.chat_id == chat.id
    deleted = await arc.deleted(deletion([1, 1, 99]))
    assert len(deleted) == 2
    assert sum(item.unavailable for item in deleted) == 1
    assert not await arc.deleted(deletion([1, 99]))
    search, more = await arc.find(ArchiveFilter(query="ВАЖНОЙ", status="deleted"), 0, 6)
    assert len(search) == 1 and not more and search[0].version_id is not None
    record = await arc.record(search[0].entry.id)
    assert record and record.entry.deleted_at and record.entry.edits == 1
    assert [v.data["text"] for v in record.versions] == [source, "Вторая версия"]
    assert record.versions[0].data["entities"][0]["type"] == "bold"
    async with ws.sessions() as session:
        stats = await repo.stats_of(session, await repo.state_of(session), qa.now)
    assert (stats.messages, stats.deleted, stats.edits) == (1, 2, 1)
    assert source.encode() not in qa.settings.db_path.read_bytes()
    unknown, _ = await arc.find(ArchiveFilter(kind=Kind.UNKNOWN), 0, 6)
    assert len(unknown) == 1
    hidden = await arc.record(unknown[0].entry.id)
    assert hidden and not hidden.versions


async def test_off_by_default_and_no_history_before_consent(qa: Harness) -> None:
    await connected(qa)
    ws, arc = qa.workspace, qa.archive
    old = qa.now
    chat = await ws.invite(PEER, "Чат")
    with pytest.raises(Problem):
        await ws.accept(OUTSIDER, chat.id)
    with pytest.raises(Problem):
        await ws.chat_action(chat.id, ChatCommand.ENABLE)
    await arc.ingest(business(old, 1, text="Без согласия"), 11, False, no_media)
    await ws.accept(PEER, chat.id)
    qa.advance()
    await arc.ingest(business(qa.now, 2, text="Чат ещё выключен"), 12, False, no_media)
    await ws.chat_action(chat.id, ChatCommand.ENABLE)
    qa.advance()
    await arc.ingest(business(old, 1, text="До согласия", edit_date=qa.now), 13, True, no_media)
    await arc.ingest(business(qa.now, 3, peer=OUTSIDER, text="Другой чат"), 14, False, no_media)
    await arc.ingest(business(qa.now, 4, text="Сохранено"), 15, False, no_media)
    results, _ = await arc.find(ArchiveFilter(), 0, 6)
    assert len(results) == 1


async def test_out_of_order_original_and_unknown_deletion(qa: Harness) -> None:
    await connected(qa)
    await accepted(qa)
    sent = qa.now
    qa.advance()
    arc = qa.archive
    edit = business(sent, 1, text="B", edit_date=qa.now)
    await arc.ingest(edit, 13, True, no_media)
    first, _ = await arc.find(ArchiveFilter(status="edited"), 0, 6)
    record = await arc.record(first[0].entry.id)
    assert record and [v.data["text"] for v in record.versions] == ["B"]
    await arc.ingest(business(sent, 1, text="A"), 12, False, no_media)
    pair = await arc.record(first[0].entry.id)
    assert pair and [v.data["text"] for v in pair.versions] == ["A", "B"]
    await arc.deleted(deletion([2]))
    await arc.ingest(business(sent, 2, text="Не было захвачено до удаления"), 11, False, no_media)
    missing, _ = await arc.find(ArchiveFilter(kind=Kind.UNKNOWN), 0, 6)
    dead = await arc.record(missing[0].entry.id)
    assert dead and not dead.versions


MEDIA = {"file_id": "file-id", "file_unique_id": "internal-key", "file_size": 5}


@pytest.mark.parametrize(
    ("field", "extra", "kind"),
    [
        ("photo", [{**MEDIA, "width": 10, "height": 20}], Kind.PHOTO),
        ("video", {**MEDIA, "width": 10, "height": 20, "duration": 3}, Kind.VIDEO),
        ("voice", {**MEDIA, "duration": 2}, Kind.VOICE),
        ("video_note", {**MEDIA, "length": 10, "duration": 2}, Kind.VIDEO_NOTE),
        ("audio", {**MEDIA, "duration": 2}, Kind.AUDIO),
        ("document", MEDIA, Kind.DOCUMENT),
        ("animation", {**MEDIA, "width": 10, "height": 20, "duration": 3}, Kind.GIF),
        (
            "sticker",
            {
                **MEDIA,
                "type": "regular",
                "width": 10,
                "height": 20,
                "is_animated": False,
                "is_video": False,
            },
            Kind.STICKER,
        ),
    ],
)
async def test_archive_media(qa: Harness, field: str, extra: Any, kind: Kind) -> None:
    await connected(qa)
    await accepted(qa)
    payload = b"synthetic attachment"
    downloads = 0

    async def transfer(file: File, cap: int) -> tuple[bytes | None, str | None]:
        nonlocal downloads
        downloads += 1
        assert file.id == "file-id" and cap >= len(payload)
        return payload, None

    original = business(qa.now, 42, caption="Подпись", **{field: extra})
    await qa.archive.ingest(original, 11, False, transfer)
    qa.advance()
    await qa.archive.ingest(
        business(
            int(original.date.timestamp()), 42, caption="Подпись 2", edit_date=qa.now, **{field: extra}
        ),
        12,
        True,
        transfer,
    )
    assert downloads == 1
    rows, _ = await qa.archive.find(ArchiveFilter(media=True, kind=kind), 0, 6)
    assert len(rows) == 1
    item = await qa.archive.record(rows[0].entry.id)
    assert item
    for v in item.versions:
        stored = await qa.archive.file(item.entry.id, v.id)
        assert v.kind == kind and stored and stored.raw == payload
    assert payload not in qa.settings.db_path.read_bytes()
    assert b"file-id" not in qa.settings.db_path.read_bytes()


class FileSession(BaseSession):
    def __init__(self, size: int | None, chunks: list[bytes]) -> None:
        super().__init__()
        self.size = size
        self.chunks = chunks

    async def close(self) -> None:
        pass

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,
    ) -> TelegramType:
        assert isinstance(method, GetFile)
        return cast(
            TelegramType,
            TelegramFile(
                file_id="id",
                file_unique_id="u",
                file_size=self.size,
                file_path="sample/test.ogg",
            ),
        )

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        for chunk in self.chunks:
            yield chunk


@pytest.mark.parametrize(("reported", "expected"), [(99, "limit"), (None, "limit"), (3, "unavailable")])
async def test_downloader_limit_and_unavailable(reported: int | None, expected: str) -> None:
    chunks = [b"123", b"456"] if expected == "limit" else []
    async with Bot(TOKEN, session=FileSession(reported, chunks)) as bot:
        assert await download(bot, File("id", "u", None, "test.ogg"), 5) == (None, expected)


async def test_storage_and_record_limit(qa: Harness) -> None:
    await connected(qa)
    await accepted(qa)

    async def transfer(file: File, cap: int) -> tuple[bytes | None, str | None]:
        return (b"x" * 930_000, None) if cap >= 930_000 else (None, "limit")

    for mid in range(1, 17):
        msg = business(qa.now, mid, document={**MEDIA, "file_unique_id": str(mid)})
        await qa.archive.ingest(msg, 20 + mid, False, transfer)
    async with qa.workspace.sessions() as session:
        stats = await repo.stats_of(session, await repo.state_of(session), qa.now)
        assert stats.attachments == 1 and stats.bytes_used < 1024**2
        assert stats.messages == qa.settings.max_records
    results, more = await qa.archive.find(ArchiveFilter(media=True), 0, 6)
    assert len(results) == 6 and more
    record = await qa.archive.record(results[0].entry.id)
    assert record and record.versions[0].data["file_status"] == "limit"


async def test_revoke_clears_archive_and_backup(qa: Harness) -> None:
    await connected(qa)
    chat = await accepted(qa)
    await qa.archive.ingest(business(qa.now, 1, text="Удалить навсегда"), 11, False, no_media)
    await asyncio.to_thread(backup, qa.settings)
    assert qa.settings.backup_path.is_file()
    with pytest.raises(Problem):
        await qa.workspace.withdraw(OUTSIDER, chat.id)
    await qa.workspace.withdraw(PEER, chat.id)
    assert not qa.settings.backup_path.exists()
    assert await qa.workspace.participant(PEER) is None
    async with qa.workspace.sessions() as session:
        assert await session.scalar(select(func.count(Revision.id))) == 0
    await qa.archive.ingest(business(qa.now, 2, text="После отзыва"), 12, False, no_media)
    assert await qa.archive.find(ArchiveFilter(), 0, 6) == ([], False)


async def test_withdraw_is_fail_closed_when_snapshot_locked(
    qa: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    await connected(qa)
    chat = await accepted(qa)
    await qa.archive.ingest(business(qa.now, 1, text="Скрыть сразу"), 11, False, no_media)
    unlink = Path.unlink

    def locked(path: Path, missing_ok: bool = False) -> None:
        if path == qa.settings.backup_path:
            raise PermissionError
        unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as local:
        local.setattr(Path, "unlink", locked)
        with pytest.raises(Problem):
            await qa.workspace.withdraw(PEER, chat.id)
        assert await qa.archive.find(ArchiveFilter(), 0, 6) == ([], False)
        assert qa.workspace.storage_problem
    await qa.workspace.prune()
    assert not qa.workspace.storage_problem and await qa.workspace.participant(PEER) is None


async def test_sensitive_scope_withdrawal_and_protection(qa: Harness) -> None:
    await connected(qa)
    chat = await accepted(qa)
    ws, arc = qa.workspace, qa.archive
    with pytest.raises(Problem):
        await ws.change_type(chat.id, Kind.SENSITIVE)
    await ws.accept(PEER, chat.id, sensitive=True)
    await ws.change_type(chat.id, Kind.SENSITIVE)
    await ws.change_type(None, Kind.SENSITIVE)
    qa.advance()
    values: list[dict[str, Any]] = [
        {"location": {"latitude": 10, "longitude": 20}},
        {"contact": {"phone_number": "123", "first_name": "Peer", "user_id": OUTSIDER}},
        {"text": "Protected", "has_protected_content": True},
        {"text": "Ephemeral", "ephemeral_message_id": 41},
        {"text": "TTL", "ttl_seconds": 5},
        {"text": "Normal"},
    ]
    for mid, value in enumerate(values, 1):
        await arc.ingest(business(qa.now, mid, **value), 20 + mid, False, no_media)
    hits, _ = await arc.find(ArchiveFilter(), 0, 6)
    assert {hit.entry.kind for hit in hits} == {Kind.SENSITIVE, Kind.TEXT}
    await ws.withdraw(PEER, chat.id, sensitive_only=True)
    hits, _ = await arc.find(ArchiveFilter(), 0, 6)
    assert [hit.entry.kind for hit in hits] == [Kind.TEXT]


async def test_telegram_timer_pauses_and_purges(qa: Harness) -> None:
    await connected(qa)
    chat = await accepted(qa)
    await qa.archive.ingest(business(qa.now, 1, text="Prior content"), 11, False, no_media)
    qa.advance()
    event = business(qa.now, 2, message_auto_delete_timer_changed={"message_auto_delete_time": 30})
    await qa.archive.ingest(event, 12, False, no_media)
    assert await qa.archive.find(ArchiveFilter(), 0, 6) == ([], False)
    with pytest.raises(Problem):
        await qa.workspace.chat_action(chat.id, ChatCommand.ENABLE)
    qa.advance()
    event = business(qa.now, 3, message_auto_delete_timer_changed={"message_auto_delete_time": 0})
    await qa.archive.ingest(event, 13, False, no_media)
    await qa.workspace.chat_action(chat.id, ChatCommand.ENABLE)


async def test_resume_keeps_only_new_edits_of_archived_messages(qa: Harness) -> None:
    await connected(qa)
    await accepted(qa)
    sent = qa.now
    await qa.archive.ingest(business(sent, 1, text="Before pause"), 11, False, no_media)
    qa.advance()
    await qa.workspace.set_paused(True)
    await qa.archive.ingest(business(qa.now, 2, text="During pause"), 12, False, no_media)
    qa.advance()
    await qa.workspace.set_paused(False)
    qa.advance()
    await qa.archive.ingest(
        business(sent, 1, text="After pause", edit_date=qa.now),
        13,
        True,
        no_media,
    )
    await qa.archive.ingest(
        business(sent, 2, text="Never archived", edit_date=qa.now),
        14,
        True,
        no_media,
    )
    hits, _ = await qa.archive.find(ArchiveFilter(status="edited"), 0, 6)
    assert len(hits) == 1
    record = await qa.archive.record(hits[0].entry.id)
    assert record and [v.data["text"] for v in record.versions] == ["Before pause", "After pause"]


async def test_media_filter_selects_matching_older_version(qa: Harness) -> None:
    await connected(qa)
    await accepted(qa)
    sent = qa.now

    async def transfer(file: File, cap: int) -> tuple[bytes | None, str | None]:
        return b"fake photo", None

    await qa.archive.ingest(
        business(sent, 5, photo=[{**MEDIA, "width": 10, "height": 20}]),
        11,
        False,
        transfer,
    )
    qa.advance()
    await qa.archive.ingest(business(sent, 5, text="Latest", edit_date=qa.now), 12, True, no_media)
    hits, _ = await qa.archive.find(ArchiveFilter(media=True), 0, 6)
    assert len(hits) == 1 and hits[0].version_id is not None and hits[0].version_kind == Kind.PHOTO
    preview = await qa.archive.file(hits[0].entry.id, hits[0].version_id)
    assert preview and preview.raw == b"fake photo"


async def test_restart_expiry_and_key_binding(qa: Harness) -> None:
    await connected(qa)
    await accepted(qa)
    await qa.archive.ingest(business(qa.now, 1, text="Перезапуск"), 11, False, no_media)
    engine, sessions = database(qa.settings)
    try:
        restarted = Workspace(qa.settings, sessions)
        await restarted.initialize()
        arc = Archive(restarted)
        hits, _ = await arc.find(ArchiveFilter(query="перезапуск"), 0, 6)
        assert len(hits) == 1
        assert not restarted.connection_view(await restarted.state()).active
        await restarted.set_connection(connection(qa.now - 4))
        assert restarted.connection_view(await restarted.state()).active
        with pytest.raises(Problem):
            wrong = Workspace(qa.settings.model_copy(update={"owner_id": OUTSIDER}), sessions)
            await wrong.initialize()
        qa.advance(DAY)
        await restarted.change_retention(None, 1)
        assert await arc.find(ArchiveFilter(), 0, 6) == ([], False)
        async with restarted.sessions() as session:
            assert await repo.count_entries(session) == 0
    finally:
        await engine.dispose()


async def test_clear_chat_and_archive_remove_file_rows(qa: Harness) -> None:
    await connected(qa)
    chat = await accepted(qa)

    async def transfer(file: File, cap: int) -> tuple[bytes | None, str | None]:
        return b"file data", None

    for mid in range(1, 3):
        await qa.archive.ingest(business(qa.now, mid, document=MEDIA), 11 + mid, False, transfer)
    rows, _ = await qa.archive.find(ArchiveFilter(), 0, 6)
    first, second = [await qa.archive.record(row.entry.id) for row in rows]
    assert first and second
    assert await qa.archive.file(first.entry.id, second.versions[0].id) is None
    await qa.workspace.chat_action(chat.id, ChatCommand.CLEAR)
    async with qa.workspace.sessions() as session:
        for model in (Entry, Revision, Attachment):
            assert await session.scalar(select(func.count()).select_from(model)) == 0
    await qa.workspace.clear(all_data=True)
    assert await qa.workspace.participant(PEER) is None
    assert (await qa.workspace.state()).connection is None


async def test_backup_restore_leaves_capture_paused(qa: Harness) -> None:
    await connected(qa)
    await accepted(qa)
    await qa.archive.ingest(business(qa.now, 1, text="Verified snapshot"), 20, False, no_media)
    await asyncio.to_thread(backup, qa.settings)
    await qa.engine.dispose()
    qa.settings.db_path.write_bytes(b"synthetic corrupt database")
    await asyncio.to_thread(restore, qa.settings)
    assert (await qa.workspace.state()).paused and not qa.settings.backup_path.exists()
    chat = await qa.workspace.participant(PEER)
    assert chat and not chat.enabled
    hits, _ = await qa.archive.find(ArchiveFilter(query="snapshot"), 0, 6)
    assert len(hits) == 1
