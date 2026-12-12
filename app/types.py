from dataclasses import dataclass
from enum import StrEnum


class Plan(StrEnum):
    FOUNDER = "Founder"
    FREE = "Free"
    PRO = "Pro"


class Kind(StrEnum):
    TEXT = "text"
    PHOTO = "photo"
    VIDEO = "video"
    VOICE = "voice"
    VIDEO_NOTE = "video_note"
    AUDIO = "audio"
    DOCUMENT = "document"
    GIF = "animation"
    STICKER = "sticker"
    SENSITIVE = "sensitive"
    UNKNOWN = "unknown"


LABELS = {
    Kind.TEXT: "Текст",
    Kind.PHOTO: "Фото",
    Kind.VIDEO: "Видео",
    Kind.VOICE: "Голосовое",
    Kind.VIDEO_NOTE: "Видеокружок",
    Kind.AUDIO: "Аудио",
    Kind.DOCUMENT: "Документ",
    Kind.GIF: "GIF",
    Kind.STICKER: "Стикер",
    Kind.SENSITIVE: "Контакт или геопозиция",
    Kind.UNKNOWN: "Неизвестный тип",
}
MEDIA_KINDS = tuple(kind for kind in Kind if kind not in {Kind.TEXT, Kind.UNKNOWN, Kind.SENSITIVE})
KINDS = (*tuple(kind for kind in Kind if kind not in {Kind.UNKNOWN, Kind.SENSITIVE}), Kind.SENSITIVE)
BITS = {kind: 1 << idx for idx, kind in enumerate(KINDS)}
NORMAL_TYPES = sum(BITS[kind] for kind in KINDS if kind != Kind.SENSITIVE)
RETENTION = (1, 7, 30)
DAY = 86400
CONSENT_POLICY = 1


@dataclass(frozen=True)
class ArchiveFilter:
    chat_id: int | None = None
    kind: Kind | None = None
    status: str | None = None
    start: int | None = None
    end: int | None = None
    query: str = ""
    media: bool = False
