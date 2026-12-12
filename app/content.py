import io
import re
from dataclasses import dataclass
from typing import Any, Protocol

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.types import Message
from aiohttp import ClientError

from app.types import Kind


class TelegramFile(Protocol):
    @property
    def file_id(self) -> str: ...

    @property
    def file_unique_id(self) -> str: ...


@dataclass(frozen=True)
class File:
    id: str
    identity: str
    size: int | None
    filename: str


@dataclass(frozen=True)
class Content:
    kind: Kind
    data: dict[str, Any]
    file: File | None = None


_EXTENSIONS = {
    Kind.PHOTO: "jpg",
    Kind.VIDEO: "mp4",
    Kind.VIDEO_NOTE: "mp4",
    Kind.VOICE: "ogg",
    Kind.AUDIO: "mp3",
    Kind.GIF: "mp4",
    Kind.DOCUMENT: "bin",
    Kind.STICKER: "webp",
}


def restricted(message: Message) -> bool:
    extra = message.model_extra or {}
    return bool(
        message.message_id <= 0
        or message.ephemeral_message_id
        or message.has_protected_content
        or message.paid_media
        or message.forward_origin
        or message.sender_chat
        or message.is_paid_post
        or message.paid_star_count
        or message.reply_to_story
        and not (message.text or message.caption)
        or message.live_photo
        or any(
            extra.get(field)
            for field in (
                "ttl",
                "ttl_seconds",
                "is_ephemeral",
                "self_destruct_period",
                "is_view_once",
                "ephemeral_message_parameters",
                "message_auto_delete_time",
            )
        )
    )


def extract(message: Message, peer_id: int, owner_id: int) -> Content | None:
    media: tuple[tuple[Kind, TelegramFile | None], ...] = (
        (Kind.PHOTO, message.photo[-1] if message.photo else None),
        (Kind.VIDEO, message.video),
        (Kind.VOICE, message.voice),
        (Kind.VIDEO_NOTE, message.video_note),
        (Kind.AUDIO, message.audio),
        (Kind.GIF, message.animation),
        (Kind.STICKER, message.sticker),
        (Kind.DOCUMENT, message.document),
    )
    entities = message.entities if message.text is not None else message.caption_entities
    data: dict[str, Any] = {
        "text": message.text if message.text is not None else message.caption or "",
        "entities": [
            entity.model_dump(mode="json", exclude_none=True)
            for entity in entities or ()
            if entity.type != "text_mention"
        ],
        "author": "owner" if message.from_user and message.from_user.id == owner_id else "peer",
    }
    # Keep only the reference. Quoted and externally replied-to content is outside this message.
    reply = message.reply_to_message
    if reply and reply.chat.id == message.chat.id and not restricted(reply):
        data["reply"] = reply.message_id
    for kind, file in media:
        if not file:
            continue
        extension = _EXTENSIONS[kind]
        if message.sticker and message.sticker.is_animated:
            extension = "tgs"
        if message.sticker and message.sticker.is_video:
            extension = "webm"
        supplied = getattr(file, "file_name", None) or f"revia.{extension}"
        filename = re.sub(r'[\x00-\x1f\x7f\\/:*?"<>|]', "_", supplied)[-160:]
        return Content(
            kind, data, File(file.file_id, file.file_unique_id, getattr(file, "file_size", None), filename)
        )
    if message.contact:
        contact = message.contact
        if contact.user_id not in {owner_id, peer_id}:
            return None
        data["contact"] = f"{contact.first_name} {contact.last_name or ''}".strip()
        data["phone"] = contact.phone_number
        return Content(Kind.SENSITIVE, data)
    location = message.location or (message.venue.location if message.venue else None)
    if location:
        if location.live_period:
            return None
        data["location"] = [location.latitude, location.longitude]
        if message.venue:
            data["venue"] = message.venue.title
        return Content(Kind.SENSITIVE, data)
    if message.text is not None:
        return Content(Kind.TEXT, data)
    return None


class DownloadTooLarge(Exception):
    pass


class CappedBuffer(io.BytesIO):
    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit

    def write(self, data: Any) -> int:
        if self.tell() + len(data) > self.limit:
            raise DownloadTooLarge
        return super().write(data)


async def download(bot: Bot, file: File, cap: int) -> tuple[bytes | None, str | None]:
    if cap <= 0 or (file.size is not None and file.size > cap):
        return None, "limit"
    try:
        remote = await bot.get_file(file.id, request_timeout=8)
        if remote.file_size is not None and remote.file_size > cap:
            return None, "limit"
        if not remote.file_path:
            return None, "unavailable"
        with CappedBuffer(cap) as target:
            await bot.download_file(remote.file_path, destination=target, timeout=12, seek=False)
            raw = target.getvalue()
            return (raw, None) if raw else (None, "unavailable")
    except DownloadTooLarge:
        return None, "limit"
    except TelegramRetryAfter:
        return None, "rate"
    except (TelegramAPIError, ClientError, OSError, TimeoutError, ValueError):
        return None, "unavailable"
