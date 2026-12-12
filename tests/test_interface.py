from collections.abc import AsyncGenerator
from typing import Any, cast

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, DeleteMessage, EditMessageText, SendMessage, SendVoice
from aiogram.methods.base import TelegramMethod, TelegramType
from aiogram.types import InlineKeyboardMarkup, Message, Update

from app.content import File
from app.handlers import Revia
from app.types import ArchiveFilter, Kind
from app.ui.controls import Controls, go
from tests.conftest import OUTSIDER, PEER, TOKEN, Harness
from tests.helpers import accepted, business, connected, no_media, user


class TestSession(BaseSession):
    __test__ = False

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod[Any]] = []
        self.counter = 100

    async def close(self) -> None:
        pass

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,
    ) -> TelegramType:
        self.calls.append(method)
        if isinstance(method, SendMessage | SendVoice):
            self.counter += 1
            reply = Message.model_validate(
                {
                    "message_id": self.counter,
                    "date": 12345,
                    "chat": {"id": method.chat_id, "type": "private"},
                },
                context={"bot": bot},
            )
            return cast(TelegramType, reply)
        if isinstance(method, AnswerCallbackQuery | DeleteMessage | EditMessageText):
            return cast(TelegramType, True)
        raise AssertionError(type(method).__name__)

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        yield b""

    def menu(self) -> SendMessage | EditMessageText:
        return next(
            method for method in reversed(self.calls) if isinstance(method, SendMessage | EditMessageText)
        )

    def text(self) -> str:
        return self.menu().text or ""


def command(at: int, from_id: int, text: str, **extra: Any) -> Update:
    return Update.model_validate(
        {
            "update_id": 1,
            "message": {
                "message_id": 15,
                "chat": {"id": from_id, "type": "private"},
                "date": at,
                "from": user(from_id),
                "text": text,
                **extra,
            },
        }
    )


def callback(at: int, uid: int, mid: int, token: str, *, chat_id: int | None = None) -> Update:
    return Update.model_validate(
        {
            "update_id": 2,
            "callback_query": {
                "id": "test",
                "from": user(uid),
                "chat_instance": "private-test",
                "data": token,
                "message": {
                    "chat": {"id": chat_id or uid, "type": "private"},
                    "date": at,
                    "message_id": mid,
                },
            },
        }
    )


def button_token(session: TestSession, text: str) -> str:
    markup = session.menu().reply_markup
    assert isinstance(markup, InlineKeyboardMarkup)
    value = next(btn.callback_data for row in markup.inline_keyboard for btn in row if btn.text == text)
    assert value
    return value


async def test_owner_start_navigation_and_outsider_denial(qa: Harness) -> None:
    session = TestSession()
    async with Bot(TOKEN, session=session) as bot:
        revia = Revia(bot, "revia_test_bot", qa.workspace)
        dispatcher = revia.dispatcher()
        owner = revia.owner_id
        await dispatcher.feed_update(bot, command(qa.now, owner, "/start"))
        assert "Автоматизация чатов" in session.text()
        assert set(dispatcher.resolve_used_update_types()) == {
            "message",
            "callback_query",
            "business_connection",
            "business_message",
            "edited_business_message",
            "deleted_business_messages",
        }
        original = revia.owner_message
        assert original is not None
        home = button_token(session, "Главное меню")
        await dispatcher.feed_update(bot, callback(qa.now, OUTSIDER, original, home))
        assert isinstance(session.calls[-1], AnswerCallbackQuery) and session.calls[-1].show_alert
        await dispatcher.feed_update(bot, callback(qa.now, owner, original, home))
        menu = session.menu()
        assert isinstance(menu, EditMessageText)
        assert menu.message_id == original
        token = button_token(session, "Удалённые")
        await dispatcher.feed_update(bot, callback(qa.now, owner, original, token))
        assert "Здесь пока нет записей" in session.text()
        await dispatcher.feed_update(bot, callback(qa.now, owner, original, token))
        assert isinstance(session.calls[-1], AnswerCallbackQuery) and session.calls[-1].show_alert
        await dispatcher.feed_update(bot, command(qa.now, OUTSIDER, "/start"))
        assert "Приглашений" in session.text()
        await dispatcher.feed_update(bot, command(qa.now, owner, "/start", business_connection_id="other"))
        assert "Приглашений" in session.text()


async def test_participant_consent_and_revocation_through_buttons(qa: Harness) -> None:
    chat = await qa.workspace.invite(PEER, "Тестовый чат")
    session = TestSession()
    async with Bot(TOKEN, session=session) as bot:
        revia = Revia(bot, "revia_test_bot", qa.workspace)
        dp = revia.dispatcher()
        await dp.feed_update(bot, command(qa.now, PEER, "/start consent"))
        assert "Согласие на архивирование" in session.text()
        mid = session.counter
        token = button_token(session, "Даю согласие")
        await dp.feed_update(bot, callback(qa.now, PEER, mid, token))
        found = await qa.workspace.participant(PEER)
        assert found and found.id == chat.id and found.consent_at == qa.now
        assert not found.enabled
        token = button_token(session, "Отозвать согласие и удалить данные")
        await dp.feed_update(bot, callback(qa.now, PEER, mid, token))
        assert "Отозвать согласие и удалить данные?" in session.text()
        token = button_token(session, "Подтверждаю удаление")
        await dp.feed_update(bot, callback(qa.now, PEER, mid, token))
        assert "Данные чата удалены" in session.text() and await qa.workspace.participant(PEER) is None


async def test_archive_pagination_media_album_and_reply(qa: Harness) -> None:
    await connected(qa)
    chat = await accepted(qa)
    for mid in range(1, 10):
        await qa.archive.ingest(business(qa.now, mid, text=f"Сообщение {mid}"), 20 + mid, False, no_media)
    first, more = await qa.archive.find(ArchiveFilter(chat_id=chat.id), 0, 6)
    second, after = await qa.archive.find(ArchiveFilter(chat_id=chat.id), 1, 6)
    assert len(first) == 6 and more and len(second) == 3 and not after
    assert {hit.entry.id for hit in first}.isdisjoint(hit.entry.id for hit in second)

    async def transfer(file: File, cap: int) -> tuple[bytes | None, str | None]:
        return b"fake test voice", None

    for mid in (11, 12):
        msg = business(
            qa.now,
            mid,
            voice={"file_id": "id", "file_unique_id": str(mid), "duration": 3},
            media_group_id="album",
            reply_to_message=business(qa.now, 1, text="Посторонняя цитата"),
        )
        await qa.archive.ingest(msg, 30 + mid, False, transfer)
    media, _ = await qa.archive.find(ArchiveFilter(kind=Kind.VOICE, media=True), 0, 6)
    record = await qa.archive.record(media[0].entry.id)
    assert record and record.reply_id and record.album and "Посторонняя" not in str(record.versions)
    album, more = await qa.archive.album(record.entry.id, 0, 6)
    assert len(album) == 2 and not more
    session = TestSession()
    async with Bot(TOKEN, session=session) as bot:
        revia = Revia(bot, "revia_test_bot", qa.workspace)
        screen = await revia.open_preview("file", record.entry.id, record.versions[0].id, go("home"))
        assert "Отправлено" in screen.text
        voice = session.calls[0]
        assert isinstance(voice, SendVoice) and voice.chat_id == revia.owner_id and voice.protect_content
        assert voice.business_connection_id is None


def test_empty_registry_rejects_malformed_and_restarted_callbacks() -> None:
    controls = Controls()
    assert controls.take(42, 7, "r:forged-token") is None


async def test_shorter_retention_requires_confirmation(qa: Harness) -> None:
    async with Bot(TOKEN, session=TestSession()) as bot:
        revia = Revia(bot, "revia_test_bot", qa.workspace)
        pending = await revia.owner_action(go("set_days", None, 1))
        assert "Сократить срок" in pending.text and (await qa.workspace.state()).retention == 7
        confirmation = pending.rows[0][0].action
        assert confirmation is not None
        await revia.owner_action(confirmation)
        assert (await qa.workspace.state()).retention == 1
