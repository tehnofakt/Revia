import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from html import escape
from time import monotonic

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.types import (
    BusinessConnection,
    BusinessMessagesDeleted,
    CallbackQuery,
    ErrorEvent,
    Message,
    Update,
)

from app.archive import Archive, Notice
from app.content import File, download
from app.telegram import LastPreview, refresh_connection, show_file, show_formatted
from app.types import LABELS, ArchiveFilter
from app.ui.controls import Action, Controls, Screen, button, go, nav
from app.ui.copy import when
from app.ui.owner import Listing, OwnerScreens, confirm, default_listing, prompt, result
from app.ui.participant import PARTICIPANT_ACTIONS, ParticipantScreens
from app.workspace import ChatCommand, Problem, Workspace

log = logging.getLogger("revia.handlers")


@dataclass(frozen=True)
class Pending:
    kind: str
    listing: Listing | None
    expires: float


def private_peer(message: Message, user_id: int) -> bool:
    return (
        message.chat.type == "private"
        and message.chat.id == user_id
        and not message.business_connection_id
        and not message.ephemeral_message_id
    )


class Revia:
    def __init__(self, bot: Bot, username: str, workspace: Workspace) -> None:
        self.bot = bot
        self.username = username
        self.workspace = workspace
        self.owner_id = workspace.settings.owner_id
        self.archive = Archive(workspace)
        self.owner = OwnerScreens(workspace, self.archive)
        self.participant = ParticipantScreens(workspace)
        self.controls = Controls()
        self.pending: Pending | None = None
        self.owner_message: int | None = None
        self.preview = LastPreview()
        self.notice_after = 0.0

    def dispatcher(self) -> Dispatcher:
        dp = Dispatcher()
        dp.message.register(self.message)
        dp.callback_query.register(self.callback)
        dp.business_connection.register(self.connection_event)
        dp.business_message.register(self.business_message)
        dp.edited_business_message.register(self.business_edit)
        dp.deleted_business_messages.register(self.business_deletion)
        dp.errors.register(self.error)
        return dp

    async def error(self, event: ErrorEvent) -> bool:
        log.error("Ошибка обработки Telegram-события (%s).", type(event.exception).__name__)
        return True

    async def show_owner(self, screen: Screen, anchor: int | None = None) -> None:
        base = self.owner_message if anchor is None else anchor
        stale = self.owner_message
        if base is not None and stale is not None and stale != base:
            self.controls.active.pop((self.owner_id, stale), None)
            await self._delete(self.owner_id, stale)
        self.owner_message = await self.controls.show(self.bot, self.owner_id, screen, base)

    async def _delete(self, user_id: int, message_id: int) -> None:
        try:
            await self.bot.delete_message(user_id, message_id, request_timeout=5)
        except TelegramAPIError:
            log.debug("Удаление сообщения Telegram не подтверждено.")

    async def message(self, event: Message) -> None:
        user = event.from_user
        if user is None or user.is_bot or not private_peer(event, user.id):
            return
        text = event.text or ""
        parts = text.split(maxsplit=1)
        command = parts[0].split("@", 1)[0].lower() if parts else ""
        policy_link = command == "/start" and parts[1:] == ["policy"]
        async with self.workspace.lock:
            if user.id != self.owner_id:
                if command == "/id":
                    await self.controls.show(self.bot, user.id, self._id(user.id))
                elif command in {"/start", "/privacy", "/help"}:
                    screen = await (
                        self.participant.render(user.id, go("policy"))
                        if policy_link
                        else self.participant.home(user.id)
                    )
                    await self.controls.show(self.bot, user.id, screen)
                return
            if command in {"/start", "/menu", "/help", "/privacy", "/id", "/cancel"}:
                self.pending = None
                await self.preview.clear(self.bot, self.owner_id)
                if policy_link:
                    screen = self.owner.policy()
                elif command == "/id":
                    screen = self._id(user.id)
                elif command == "/privacy":
                    screen = await self.owner.privacy()
                elif command == "/help":
                    screen = await self.owner.connection(self.username)
                elif (
                    command == "/start"
                    and self.owner_message is None
                    and not (await self.workspace.state()).connection
                ):
                    screen = await self.owner.connection(self.username)
                else:
                    screen = await self.owner.home()
                await self.show_owner(screen)
            elif self.pending:
                await self.input(event, text)

    def _id(self, user_id: int) -> Screen:
        return Screen(
            f"<b>Ваш Telegram ID</b>\n\n<code>{user_id}</code>", [nav(participant=user_id != self.owner_id)]
        )

    async def input(self, event: Message, text: str) -> None:
        pending, self.pending = self.pending, None
        assert pending is not None
        if pending.expires < monotonic():
            await self.show_owner(result("Время ввода истекло.", go("home")))
            return
        text = text.strip()
        try:
            if pending.kind == "invite":
                peer, _, label = text.partition(" ")
                if not peer.isascii() or not peer.isdecimal() or len(peer) > 16:
                    raise Problem("Введите числовой ID, пробел и название чата.")
                chat = await self.workspace.invite(int(peer), label)
                screen = await self.owner.chat(chat.id, self.username, info="Чат сохранён.")
            elif pending.kind == "query":
                if not 1 <= len(text) <= 100:
                    raise Problem("Запрос должен содержать от 1 до 100 знаков.")
                listing = pending.listing
                assert listing is not None
                listing = replace(listing, filters=replace(listing.filters, query=text))
                screen = await self.owner.listing(listing, 0)
            else:
                listing = pending.listing
                assert listing is not None
                start, end = self._period(text)
                listing = replace(listing, filters=replace(listing.filters, start=start, end=end))
                screen = await self.owner.filters(listing)
        except Problem as exc:
            self.pending = pending
            screen = prompt(pending.kind, pending.listing, str(exc))
        await self._delete(self.owner_id, event.message_id)
        await self.show_owner(screen)

    def _period(self, text: str) -> tuple[int, int]:
        try:
            first, last = text.split()
            start = datetime.strptime(first, "%d.%m.%Y").replace(tzinfo=self.owner.tz)
            end = datetime.strptime(last, "%d.%m.%Y").replace(tzinfo=self.owner.tz)
            if start > end or not (1970 <= start.year <= end.year <= 2100):
                raise ValueError
        except ValueError:
            raise Problem("Укажите две даты по порядку в формате ДД.ММ.ГГГГ.") from None
        return int(start.timestamp()), int((end + timedelta(days=1)).timestamp())

    async def callback(self, query: CallbackQuery) -> None:
        user_id, message = query.from_user.id, query.message
        if not isinstance(message, Message) or not private_peer(message, user_id):
            await query.answer("Откройте личный чат с Revia.", show_alert=True)
            return
        async with self.workspace.lock:
            action = self.controls.take(user_id, message.message_id, query.data or "")
            if action is None:
                await query.answer("Кнопка устарела. Откройте /start.", show_alert=True)
                return
            if user_id != self.owner_id and action.name not in PARTICIPANT_ACTIONS:
                await query.answer("Архив доступен владельцу.", show_alert=True)
                return
            await query.answer()
            if user_id != self.owner_id:
                screen = (
                    self._id(user_id)
                    if action.name == "id"
                    else await self.participant.render(user_id, action)
                )
                await self.controls.show(self.bot, user_id, screen, message.message_id)
                if action.name in {"delete_my", "delete_sensitive"}:
                    await self.preview.clear(self.bot, self.owner_id)
                    if self.owner_message is not None:
                        await self.show_owner(await self.owner.home())
                return
            self.pending = None
            await self.preview.clear(self.bot, self.owner_id)
            try:
                screen = await self.owner_action(action)
            except Problem as exc:
                screen = result(str(exc), go("home"))
            except TelegramAPIError as exc:
                log.info("Telegram не выполнил действие (%s).", type(exc).__name__)
                screen = result("Telegram не выполнил действие. Повторите позже.", go("home"))
            await self.show_owner(screen, message.message_id)

    async def owner_action(self, action: Action) -> Screen:
        name, args = action.name, action.args
        screens = self.owner
        direct: dict[str, Callable[..., Awaitable[Screen]]] = {
            "home": screens.home,
            "settings": screens.settings,
            "stats": screens.stats,
            "chats": screens.chats,
            "pick_chat": self._pick_chat,
            "list": screens.listing,
            "filters": screens.filters,
            "record": screens.record,
            "versions": screens.versions,
            "retention": screens.retention,
            "types": screens.types,
            "privacy": screens.privacy,
            "notices": screens.notifications,
        }
        if name in direct:
            return await direct[name](*args)
        if name == "section":
            return await screens.listing(default_listing(args[0]), 0)
        if name == "chat":
            return await screens.chat(args[0], self.username, args[1])
        if name in {"connection", "refresh"}:
            if name == "refresh":
                await refresh_connection(self.bot, self.workspace)
            return await screens.connection(self.username)
        if name == "profile":
            return screens.profile()
        if name == "storage":
            return await screens.stats(True)
        if name == "policy":
            return screens.policy()
        if name == "pick_kind":
            return screens.pick_kind(args[0])
        if name == "prompt":
            self.pending = Pending(args[0], args[1], monotonic() + 300)
            return prompt(*args)
        if name == "confirm":
            return confirm(*args)
        if name == "apply":
            return await self.apply(*args)
        if name == "toggle_notice":
            await self.workspace.toggle_notice(args[0])
            return await screens.notifications("Настройка сохранена.")
        if name == "toggle_type":
            await self.workspace.change_type(*args)
            return await screens.types(args[0])
        if name == "set_days":
            chat_id, days = args
            if await self.workspace.shorter_retention(chat_id, days):
                return Screen(
                    "<b>Сократить срок хранения?</b>\n\nЗаписи за пределами нового срока будут удалены.",
                    [[button("Подтвердить", "apply_days", chat_id, days)], nav(go("retention", chat_id))],
                )
        if name in {"set_days", "apply_days"}:
            await self.workspace.change_retention(*args)
            return result("Срок хранения сохранён.", go("retention", args[0]))
        if name == "chat_action":
            await self.workspace.chat_action(args[1], ChatCommand(args[0]))
            return await screens.chat(args[1], self.username, info="Настройка сохранена.")
        if name in {"file", "formatted"}:
            return await self.open_preview(name, *args)
        return await screens.home()

    async def _pick_chat(self, listing: Listing, page: int) -> Screen:
        return await self.owner.chats(page, listing)

    async def apply(self, command: str, chat_id: int | None) -> Screen:
        workspace = self.workspace
        if command in {"pause", "resume"}:
            await workspace.set_paused(command == "pause")
            status = "Архивирование приостановлено." if command == "pause" else "Общая пауза снята."
            return result(status, go("settings"))
        if command in {"clear", "clear_all"}:
            await workspace.clear(all_data=command == "clear_all")
            all_data = command == "clear_all"
            return result(
                "Данные Revia удалены." if all_data else "Архив очищен.",
                go("privacy" if all_data else "storage"),
            )
        assert chat_id is not None
        if command == "remove":
            await workspace.chat_action(chat_id, ChatCommand.REMOVE)
            return result("Чат и его данные удалены.", go("chats", 0))
        op = ChatCommand.CLEAR if command == "clear_chat" else ChatCommand(command)
        await workspace.chat_action(chat_id, op)
        statuses = {
            ChatCommand.CLEAR: "Данные чата удалены.",
            ChatCommand.ENABLE: "Архивирование чата разрешено.",
            ChatCommand.DISABLE: "Архивирование чата выключено.",
        }
        return await self.owner.chat(chat_id, self.username, info=statuses[op])

    async def open_preview(self, kind: str, entry_id: int, version_id: int, back: Action) -> Screen:
        message = None
        if kind == "file":
            media = await self.archive.file(entry_id, version_id)
            if media:
                message = await show_file(self.bot, self.owner_id, media)
        else:
            record = await self.archive.record(entry_id, version_id)
            version = next((v for v in record.versions if v.id == version_id), None) if record else None
            if version and version.data.get("text"):
                message = await show_formatted(self.bot, self.owner_id, version)
        self.preview.message_id = message.message_id if message else None
        return await self.owner.record(
            entry_id,
            back,
            version_id,
            info="Отправлено в этот чат." if message else "Содержимое недоступно.",
        )

    async def connection_event(self, event: BusinessConnection, event_update: Update) -> None:
        async with self.workspace.lock:
            _, notify = await self.workspace.set_connection(event, event_update.update_id)
            if notify:
                await self.notice_connection("Telegram отключил подключение.")

    async def _media(self, file: File, cap: int) -> tuple[bytes | None, str | None]:
        return await download(self.bot, file, cap)

    async def business_message(self, event: Message, event_update: Update) -> None:
        async with self.workspace.lock:
            await self.archive.ingest(event, event_update.update_id, False, self._media)

    async def business_edit(self, event: Message, event_update: Update) -> None:
        async with self.workspace.lock:
            notice = await self.archive.ingest(event, event_update.update_id, True, self._media)
            if notice:
                await self.notify(notice, edited=True)

    async def business_deletion(self, event: BusinessMessagesDeleted) -> None:
        async with self.workspace.lock:
            notices = await self.archive.deleted(event)
            if len(notices) == 1:
                await self.notify(notices[0])
            elif notices:
                first = notices[0]
                listing = Listing(
                    "Удалённые",
                    ArchiveFilter(chat_id=first.chat_id, status="deleted"),
                    go("chat", first.chat_id, 0),
                    fixed_status="deleted",
                    fixed_chat=True,
                )
                await self._notice(
                    Screen(
                        f"<b>Удалено сообщений · {len(notices)}</b>\n\nЧат · {escape(first.chat_label)}",
                        [
                            [button("Открыть удалённые", "list", listing, 0)],
                            [button("Настройки уведомлений", "notices")],
                        ],
                    ),
                    first.quiet,
                )

    async def notify(self, notice: Notice, *, edited: bool = False) -> None:
        title = "Сообщение изменено" if edited else "Сообщение удалено"
        event = "Изменено" if edited else "Удаление зафиксировано"
        body = (
            f"<b>{title}</b>\n\nЧат · {escape(notice.chat_label)}\nТип · {LABELS[notice.kind]}\n"
            f"Отправлено · {when(notice.sent, self.owner.tz)}\n{event} · {when(notice.at, self.owner.tz)}"
        )
        if notice.unavailable:
            body += "\n\nСодержимое недоступно."
        listing = Listing(
            "История чата",
            ArchiveFilter(chat_id=notice.chat_id),
            go("chat", notice.chat_id, 0),
            fixed_chat=True,
        )
        await self._notice(
            Screen(
                body,
                [
                    [
                        button(
                            "Открыть запись",
                            "record",
                            notice.entry_id,
                            go("list", listing, 0),
                            notice.version_id,
                            edited,
                        )
                    ],
                    [
                        button("История чата", "list", listing, 0),
                        button("Настройки уведомлений", "notices"),
                    ],
                ],
            ),
            notice.quiet,
        )

    async def notice_connection(self, reason: str) -> None:
        state = await self.workspace.state()
        await self._notice(
            Screen(
                f"<b>Подключение Revia</b>\n\n{escape(reason)}",
                [[button("Проверить подключение", "refresh")]],
            ),
            state.quiet,
        )

    async def _notice(self, screen: Screen, quiet: bool) -> None:
        if monotonic() < self.notice_after:
            return
        try:
            await self.controls.show(self.bot, self.owner_id, screen, silent=quiet)
        except TelegramRetryAfter as exc:
            self.notice_after = monotonic() + exc.retry_after
        except TelegramAPIError as exc:
            log.info("Уведомление не доставлено (%s).", type(exc).__name__)
