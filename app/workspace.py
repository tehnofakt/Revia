import asyncio
import base64
import hmac
import shutil
import time
from dataclasses import dataclass
from enum import IntEnum, StrEnum

from aiogram.types import BusinessConnection
from sqlalchemy import delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import repository as repo
from app.config import Settings
from app.models import Chat, Entry, Revision, State
from app.security import Vault
from app.types import BITS, CONSENT_POLICY, DAY, RETENTION, Kind

INVITE_TTL = 3 * DAY
MIB = 1024 * 1024
MAX_CHATS = 250
BACKUP_TTL = DAY


class Problem(Exception):
    """Owner-facing error containing no credentials or message content."""


class ChatCommand(StrEnum):
    ENABLE = "enable"
    DISABLE = "disable"
    NOTIFY = "notify"
    CLEAR = "clear"
    REMOVE = "remove"


class Erase(IntEnum):
    SENSITIVE = 1
    ARCHIVE = 2
    CHAT = 3


@dataclass(frozen=True)
class ConnectionView:
    active: bool
    date: int | None
    reason: str
    permissions: tuple[str, ...]

    @property
    def other_rights(self) -> int:
        return len(self.permissions)


def stamp() -> int:
    return int(time.time())


def consented(chat: Chat) -> bool:
    return chat.consent_at is not None and chat.consent_policy == CONSENT_POLICY and chat.pending_erase == 0


class Workspace:
    def __init__(self, settings: Settings, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.settings = settings
        self.sessions = sessions
        self.vault = Vault(
            base64.urlsafe_b64decode(settings.archive_key.get_secret_value()),
            settings.owner_id,
            settings.bot_id,
        )
        self.identity = self.vault.token("workspace", "identity")
        self.lock = asyncio.Lock()
        self.connection_checked = False
        self.connection_reason = "Проверка Telegram ещё не выполнена."
        self.storage_problem = False

    async def initialize(self) -> None:
        async with self.sessions.begin() as session:
            known = await session.get(State, 1)
            if known is None:
                session.add(State(id=1, identity=self.identity))
            elif not hmac.compare_digest(known.identity, self.identity):
                raise Problem("База принадлежит другому боту, владельцу или ключу.")
        for path in self.settings.staging_paths:
            await asyncio.to_thread(path.unlink, missing_ok=True)

    def peer(self, peer_id: int) -> str:
        return self.vault.token("peer", str(peer_id))

    def message_key(self, chat: Chat, message_id: int) -> str:
        return self.vault.token("message", f"{chat.peer}/{message_id}")

    def label(self, chat: Chat) -> str:
        return self.vault.open(chat.label, f"label/{chat.peer}").decode()

    async def peer_chat(self, session: AsyncSession, peer_id: int) -> Chat | None:
        return (await session.scalars(select(Chat).where(Chat.peer == self.peer(peer_id)))).one_or_none()

    async def state(self) -> State:
        async with self.sessions() as session:
            return await repo.state_of(session)

    async def connection_id(self, state: State) -> str | None:
        if state.connection is None:
            return None
        return str(self.vault.json(state.connection, "connection")["id"])

    def connection_view(self, state: State) -> ConnectionView:
        data = self.vault.json(state.connection, "connection") if state.connection else {}
        active = state.connection_enabled and self.connection_checked
        if not state.connection:
            reason = "Telegram ещё не прислал подключение."
        elif not self.connection_checked:
            reason = self.connection_reason
        elif not state.connection_enabled:
            reason = "Telegram сообщает, что подключение отключено."
        else:
            reason = "Telegram подтвердил подключение."
        return ConnectionView(active, state.connection_date, reason, tuple(sorted(data.get("rights", {}))))

    async def set_connection(
        self,
        value: BusinessConnection,
        update_id: int | None = None,
    ) -> tuple[bool, bool]:
        if value.user.id != self.settings.owner_id:
            return False, False
        now = stamp()
        async with self.sessions.begin() as session:
            state = await repo.state_of(session)
            known_id = await self.connection_id(state)
            since = int(value.date.timestamp())
            if update_id is None and known_id != value.id:
                return False, False
            if (
                known_id is not None
                and value.id != known_id
                and (since < (state.connection_date or 0) or not value.is_enabled)
            ):
                return False, False
            if update_id is not None and now - state.connection_seen < 6 * DAY:
                if update_id <= state.connection_update:
                    return False, False
            rights = value.rights.model_dump(exclude_none=True) if value.rights else {}
            data = {"id": value.id, "rights": {k: v for k, v in rights.items() if v is True}}
            previous = self.vault.json(state.connection, "connection") if state.connection else None
            changed = previous != data or state.connection_enabled != value.is_enabled
            if changed:
                state.connection = self.vault.seal_json(data, "connection")
                state.connection_date = since
                state.connection_enabled = value.is_enabled
                if update_id is not None:
                    state.last_event = now
            if update_id is not None:
                state.connection_seen = now
                state.connection_update = update_id
            should_notify = changed and not value.is_enabled and state.notify_connection
        self.connection_checked = True
        return changed, should_notify

    def connection_failed(self, reason: str) -> None:
        self.connection_checked = False
        self.connection_reason = reason

    async def invalidate_backup(self) -> None:
        try:
            for path in (self.settings.backup_path, *self.settings.staging_paths):
                await asyncio.to_thread(path.unlink, missing_ok=True)
            self.storage_problem = False
        except OSError:
            self.storage_problem = True
            raise Problem("Не удалось удалить управляемую копию. Архивирование приостановлено.") from None

    async def invite(self, peer_id: int, label: str) -> Chat:
        if not 0 < peer_id < 2**52 or peer_id == self.settings.owner_id:
            raise Problem("Нужен числовой Telegram ID собеседника.")
        label = " ".join(label.split())
        if not 1 <= len(label) <= 48 or not all(char.isprintable() for char in label):
            raise Problem("Введите название чата длиной от 1 до 48 знаков.")
        now = stamp()
        async with self.sessions.begin() as session:
            chat = await self.peer_chat(session, peer_id)
            if chat is None:
                total = await session.scalar(select(func.count(Chat.id)))
                if total is not None and total >= MAX_CHATS:
                    raise Problem("Достигнут лимит настроенных чатов.")
                peer = self.peer(peer_id)
                chat = Chat(
                    peer=peer, label=self.vault.seal(label.encode(), f"label/{peer}"), invited_at=now
                )
                session.add(chat)
            else:
                if chat.pending_erase:
                    raise Problem("Данные этого чата ещё удаляются.")
                chat.label = self.vault.seal(label.encode(), f"label/{chat.peer}")
                if not consented(chat):
                    chat.invited_at = now
            return chat

    async def participant(self, peer_id: int) -> Chat | None:
        async with self.sessions() as session:
            return await self.peer_chat(session, peer_id)

    async def accept(self, peer_id: int, chat_id: int, *, sensitive: bool = False) -> None:
        now = stamp()
        async with self.sessions.begin() as session:
            chat = await self.peer_chat(session, peer_id)
            if chat is None or chat.id != chat_id or chat.pending_erase:
                raise Problem("Приглашение больше не действует.")
            if sensitive:
                if not consented(chat):
                    raise Problem("Сначала дайте согласие на обычный архив.")
                if chat.sensitive_at is None:
                    chat.sensitive_at = now
            elif not consented(chat):
                if now >= chat.invited_at + INVITE_TTL:
                    raise Problem("Срок приглашения истёк. Попросите владельца обновить его.")
                chat.consent_at = now
                chat.consent_policy = CONSENT_POLICY
                chat.enabled = False

    async def withdraw(self, peer_id: int, chat_id: int, *, sensitive_only: bool = False) -> None:
        async with self.sessions.begin() as session:
            chat = await self.peer_chat(session, peer_id)
            if chat is None or chat.id != chat_id:
                raise Problem("Данные этого чата уже удалены.")
            chat.pending_erase = max(chat.pending_erase, Erase.SENSITIVE if sensitive_only else Erase.CHAT)
            chat.sensitive_at = None
            chat.types &= ~BITS[Kind.SENSITIVE]
        await self.finish_erasure()

    async def finish_erasure(self) -> None:
        async with self.sessions.begin() as session:
            waiting = list(await session.scalars(select(Chat).where(Chat.pending_erase > 0)))
            if not waiting:
                return
            await self.invalidate_backup()
            for chat in waiting:
                if chat.pending_erase == Erase.CHAT:
                    await session.delete(chat)
                    continue
                if chat.pending_erase == Erase.ARCHIVE:
                    await repo.forget_entries(session, chat.id)
                elif chat.pending_erase == Erase.SENSITIVE:
                    await session.execute(
                        delete(Entry).where(
                            Entry.chat_id == chat.id,
                            or_(
                                Entry.kind == Kind.SENSITIVE,
                                exists().where(
                                    Revision.entry_id == Entry.id,
                                    Revision.kind == Kind.SENSITIVE,
                                ),
                            ),
                        )
                    )
                chat.pending_erase = 0

    async def chat_action(self, chat_id: int, command: ChatCommand) -> None:
        async with self.sessions.begin() as session:
            chat = await session.get(Chat, chat_id)
            if chat is None:
                raise Problem("Чат уже удалён.")
            if command == ChatCommand.ENABLE:
                if not consented(chat):
                    raise Problem("Собеседник ещё не дал согласие.")
                if chat.timer_blocked:
                    raise Problem("Отключите автоудаление в Telegram. Revia ждёт событие о снятии таймера.")
                if not chat.enabled:
                    chat.enabled, chat.capture_after = True, stamp()
            elif command == ChatCommand.DISABLE:
                chat.enabled = False
            elif command == ChatCommand.NOTIFY:
                chat.notify = not chat.notify
            else:
                await self.invalidate_backup()
                if command == ChatCommand.REMOVE:
                    await session.delete(chat)
                else:
                    await repo.forget_entries(session, chat.id)
                    chat.capture_after = stamp()
                    chat.enabled = False

    async def change_type(self, chat_id: int | None, kind: Kind) -> None:
        async with self.sessions.begin() as session:
            target: Chat | State | None
            target = (
                await session.get(Chat, chat_id) if chat_id is not None else await repo.state_of(session)
            )
            if target is None:
                raise Problem("Чат уже удалён.")
            bit = BITS[kind]
            if isinstance(target, Chat) and kind == Kind.SENSITIVE and not target.types & bit:
                if not consented(target) or target.sensitive_at is None:
                    raise Problem("Собеседник ещё не разрешил хранение контактов и геопозиций.")
            target.types ^= bit

    async def change_retention(self, chat_id: int | None, days: int | None) -> None:
        if days not in RETENTION and (days is not None or chat_id is None):
            raise Problem("Выберите доступный срок хранения.")
        async with self.sessions.begin() as session:
            state = await repo.state_of(session)
            if chat_id is None:
                assert days is not None
                state.retention = days
            else:
                chat = await session.get(Chat, chat_id)
                if chat is None:
                    raise Problem("Чат уже удалён.")
                chat.retention = days
            await session.flush()
            # A snapshot of the old settings could restore a longer retention window.
            await self.invalidate_backup()
            await session.execute(delete(Entry).where(Entry.id.in_(repo.expired(state, stamp()))))

    async def shorter_retention(self, chat_id: int | None, days: int | None) -> bool:
        async with self.sessions() as session:
            state = await repo.state_of(session)
            if chat_id is None:
                return days is not None and days < state.retention
            chat = await session.get(Chat, chat_id)
            if chat is None:
                raise Problem("Чат уже удалён.")
            current = min(chat.retention or state.retention, state.retention)
            new = min(days or state.retention, state.retention)
            return new < current

    async def set_paused(self, paused: bool) -> None:
        async with self.sessions.begin() as session:
            state = await repo.state_of(session)
            if state.paused != paused:
                await self.invalidate_backup()
                state.paused, state.capture_after = paused, stamp()

    async def toggle_notice(self, name: str) -> None:
        keys = {
            "deleted": "notify_deleted",
            "edited": "notify_edited",
            "connection": "notify_connection",
            "quiet": "quiet",
        }
        if name not in keys:
            raise Problem("Настройка устарела.")
        async with self.sessions.begin() as session:
            state = await repo.state_of(session)
            attr = keys[name]
            setattr(state, attr, not getattr(state, attr))

    async def clear(self, *, all_data: bool = False) -> None:
        async with self.sessions.begin() as session:
            await self.invalidate_backup()
            state = await repo.state_of(session)
            if all_data:
                await session.execute(delete(Chat))
                await session.delete(state)
                await session.flush()
                session.add(State(id=1, identity=self.identity))
                self.connection_checked = False
            else:
                await repo.forget_entries(session)
                state.paused, state.capture_after = True, stamp()

    async def prune(self) -> None:
        await self.finish_erasure()
        now = stamp()
        async with self.sessions.begin() as session:
            state = await repo.state_of(session)
            expired = repo.expired(state, now)
            invites = select(Chat.id).where(Chat.consent_at.is_(None), Chat.invited_at <= now - INVITE_TTL)
            if await session.scalar(expired.limit(1)) or await session.scalar(invites.limit(1)):
                await self.invalidate_backup()
                await session.execute(delete(Entry).where(Entry.id.in_(expired)))
                await session.execute(delete(Chat).where(Chat.id.in_(invites)))
        try:
            modified = (await asyncio.to_thread(self.settings.backup_path.stat)).st_mtime
        except FileNotFoundError:
            return
        if modified <= now - BACKUP_TTL:
            await self.invalidate_backup()

    async def disk_room(self) -> int:
        free = (await asyncio.to_thread(shutil.disk_usage, self.settings.db_path.parent)).free
        return max(0, free - self.settings.min_free_mib * MIB)

    async def capacity(self, session: AsyncSession) -> int:
        logical = self.settings.max_archive_mib * MIB - await repo.bytes_used(session)
        return min(logical, await self.disk_room() // 3)
