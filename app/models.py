from sqlalchemy import Boolean, ForeignKey, Index, Integer, LargeBinary, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.types import NORMAL_TYPES


class Base(DeclarativeBase):
    pass


class State(Base):
    __tablename__ = "state"

    id: Mapped[int] = mapped_column(primary_key=True)
    identity: Mapped[str] = mapped_column(String(64))
    connection: Mapped[bytes | None] = mapped_column(LargeBinary)
    connection_date: Mapped[int | None]
    connection_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    connection_seen: Mapped[int] = mapped_column(Integer, default=0)
    connection_update: Mapped[int] = mapped_column(Integer, default=0)
    paused: Mapped[bool] = mapped_column(Boolean, default=True)
    capture_after: Mapped[int] = mapped_column(Integer, default=0)
    types: Mapped[int] = mapped_column(Integer, default=NORMAL_TYPES)
    retention: Mapped[int] = mapped_column(Integer, default=7)
    notify_deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    notify_edited: Mapped[bool] = mapped_column(Boolean, default=False)
    notify_connection: Mapped[bool] = mapped_column(Boolean, default=True)
    quiet: Mapped[bool] = mapped_column(Boolean, default=True)
    last_event: Mapped[int | None]


class Chat(Base):
    __tablename__ = "chats"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    peer: Mapped[str] = mapped_column(String(64), unique=True)
    label: Mapped[bytes] = mapped_column(LargeBinary)
    invited_at: Mapped[int]
    consent_at: Mapped[int | None]
    consent_policy: Mapped[int | None]
    sensitive_at: Mapped[int | None]
    pending_erase: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    timer_blocked: Mapped[bool] = mapped_column(Boolean, default=False)
    timer_at: Mapped[int] = mapped_column(Integer, default=0)
    timer_update: Mapped[int] = mapped_column(Integer, default=0)
    capture_after: Mapped[int] = mapped_column(Integer, default=0)
    notify: Mapped[bool] = mapped_column(Boolean, default=True)
    types: Mapped[int] = mapped_column(Integer, default=NORMAL_TYPES)
    retention: Mapped[int | None]


class Entry(Base):
    __tablename__ = "entries"
    __table_args__ = (
        UniqueConstraint("chat_id", "message_key"),
        Index("ix_entries_chat_sent", "chat_id", "sent_at"),
        Index("ix_entries_chat_album", "chat_id", "album_key"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"))
    message_key: Mapped[str] = mapped_column(String(64))
    album_key: Mapped[str | None] = mapped_column(String(64))
    sent_at: Mapped[int | None]
    seen_at: Mapped[int]
    deleted_at: Mapped[int | None]
    kind: Mapped[str] = mapped_column(String(16))
    edits: Mapped[int] = mapped_column(Integer, default=0)


class Attachment(Base):
    __tablename__ = "attachments"
    __table_args__ = (UniqueConstraint("entry_id", "file_key"), Index("ix_attachments_size", "size"))

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("entries.id", ondelete="CASCADE"))
    file_key: Mapped[str] = mapped_column(String(64))
    size: Mapped[int]
    data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)


class Revision(Base):
    __tablename__ = "revisions"
    __table_args__ = (
        UniqueConstraint("entry_id", "update_id"),
        Index("ix_revisions_entry_at", "entry_id", "at", "update_id"),
        Index("ix_revisions_size", "size"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("entries.id", ondelete="CASCADE"))
    attachment_id: Mapped[int | None] = mapped_column(ForeignKey("attachments.id", ondelete="SET NULL"))
    update_id: Mapped[int]
    at: Mapped[int]
    is_edit: Mapped[bool]
    kind: Mapped[str] = mapped_column(String(16))
    fingerprint: Mapped[str] = mapped_column(String(64))
    payload: Mapped[bytes] = mapped_column(LargeBinary)
    size: Mapped[int]
