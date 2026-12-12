from typing import Any

from aiogram.types import BusinessConnection, BusinessMessagesDeleted, Message

from app.content import File
from app.models import Chat
from app.workspace import ChatCommand
from tests.conftest import CONNECTION, OWNER, PEER, Harness


def user(user_id: int) -> dict[str, Any]:
    return {"id": user_id, "is_bot": False, "first_name": "Test"}


def connection(at: int, owner: int = OWNER, active: bool = True, **extra: Any) -> BusinessConnection:
    payload = {
        "id": CONNECTION,
        "user": user(owner),
        "user_chat_id": owner,
        "date": at,
        "is_enabled": active,
        **extra,
    }
    return BusinessConnection.model_validate(payload)


def business(at: int, mid: int, peer: int = PEER, **extra: Any) -> Message:
    payload = {
        "message_id": mid,
        "date": at,
        "chat": {"id": peer, "type": "private"},
        "from": user(peer),
        "business_connection_id": CONNECTION,
        **extra,
    }
    return Message.model_validate(payload)


def deletion(ids: list[int], peer: int = PEER) -> BusinessMessagesDeleted:
    return BusinessMessagesDeleted.model_validate(
        {
            "business_connection_id": CONNECTION,
            "chat": {"id": peer, "type": "private"},
            "message_ids": ids,
        }
    )


async def no_media(file: File, cap: int) -> tuple[bytes | None, str | None]:
    raise AssertionError("Should not request a file")


async def accepted(qa: Harness, peer: int = PEER, *, enable: bool = True) -> Chat:
    chat = await qa.workspace.invite(peer, "Тестовый чат")
    await qa.workspace.accept(peer, chat.id)
    if enable:
        await qa.workspace.chat_action(chat.id, ChatCommand.ENABLE)
    qa.advance()
    return chat


async def connected(qa: Harness) -> None:
    await qa.workspace.set_connection(connection(qa.now), 10)
    await qa.workspace.set_paused(False)
    qa.advance()
