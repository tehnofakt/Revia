import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import BufferedInputFile, Message, MessageEntity

from app.archive import ArchivedFile, Version
from app.types import Kind
from app.ui.controls import NO_PREVIEW
from app.workspace import Workspace

log = logging.getLogger("revia.telegram")


async def refresh_connection(bot: Bot, workspace: Workspace) -> str | None:
    state = await workspace.state()
    known = await workspace.connection_id(state)
    if known is None:
        return None
    try:
        value = await bot.get_business_connection(known, request_timeout=8)
    except TelegramBadRequest:
        reason = "Telegram не находит подключение. Подключите бота заново."
    except TelegramAPIError:
        reason = "Не удалось проверить подключение. Revia повторит попытку."
    else:
        if value.user.id == workspace.settings.owner_id and value.id == known:
            _, notify = await workspace.set_connection(value)
            return "Telegram отключил подключение." if notify else None
        reason = "Telegram вернул несоответствующее подключение."
    notify = workspace.connection_checked and state.connection_enabled and state.notify_connection
    workspace.connection_failed(reason)
    return reason if notify else None


async def show_file(bot: Bot, owner: int, media: ArchivedFile) -> Message:
    file = BufferedInputFile(media.raw, filename=media.filename)
    # Native formats first. A document fallback keeps valid but client-specific formats accessible.
    methods: dict[Kind, Callable[..., Awaitable[Message]]] = {
        Kind.PHOTO: bot.send_photo,
        Kind.VIDEO: bot.send_video,
        Kind.VOICE: bot.send_voice,
        Kind.VIDEO_NOTE: bot.send_video_note,
        Kind.AUDIO: bot.send_audio,
        Kind.GIF: bot.send_animation,
        Kind.STICKER: bot.send_sticker,
        Kind.DOCUMENT: bot.send_document,
    }
    method = methods[media.kind]
    try:
        return await method(owner, file, protect_content=True, disable_notification=True)
    except TelegramBadRequest:
        if media.kind == Kind.DOCUMENT:
            raise
        return await bot.send_document(owner, file, protect_content=True, disable_notification=True)


async def show_formatted(bot: Bot, owner: int, version: Version) -> Message:
    body = str(version.data["text"])
    entities = [MessageEntity.model_validate(entity) for entity in version.data.get("entities", [])]
    try:
        return await bot.send_message(
            owner,
            body,
            entities=entities,
            protect_content=True,
            link_preview_options=NO_PREVIEW,
            disable_notification=True,
        )
    except TelegramBadRequest:
        return await bot.send_message(
            owner, body, protect_content=True, link_preview_options=NO_PREVIEW, disable_notification=True
        )


@dataclass
class LastPreview:
    message_id: int | None = None

    async def clear(self, bot: Bot, owner_id: int) -> None:
        preview, self.message_id = self.message_id, None
        if preview is None:
            return
        try:
            await bot.delete_message(owner_id, preview, request_timeout=5)
        except TelegramAPIError:
            log.debug("Очистка показа в Telegram не подтверждена.")
