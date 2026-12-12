from collections.abc import AsyncGenerator
from dataclasses import dataclass

from sqlalchemy import Select, delete, exists, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Attachment, Chat, Entry, Revision, State
from app.types import CONSENT_POLICY, DAY, MEDIA_KINDS, ArchiveFilter, Kind


@dataclass(frozen=True)
class Stats:
    messages: int
    deleted: int
    edits: int
    attachments: int
    chats: int
    allowed: int
    bytes_used: int


async def state_of(session: AsyncSession) -> State:
    return (await session.scalars(select(State).where(State.id == 1))).one()


def expired(state: State, now: int) -> Select[tuple[int]]:
    days = func.min(func.coalesce(Chat.retention, state.retention), state.retention)
    until = func.coalesce(Entry.sent_at, Entry.deleted_at, Entry.seen_at) + days * DAY
    return select(Entry.id).join(Chat, Entry.chat_id == Chat.id).where(until <= now)


def visible(state: State, now: int) -> Select[tuple[Entry, Chat]]:
    return (
        select(Entry, Chat)
        .join(Chat, Entry.chat_id == Chat.id)
        .where(
            Chat.consent_policy == CONSENT_POLICY,
            Chat.consent_at.is_not(None),
            Chat.pending_erase == 0,
            Entry.id.not_in(expired(state, now)),
        )
    )


def filtered(state: State, now: int, filters: ArchiveFilter) -> Select[tuple[Entry, Chat]]:
    stmt = visible(state, now)
    when = func.coalesce(Entry.sent_at, Entry.deleted_at, Entry.seen_at)
    if filters.chat_id is not None:
        stmt = stmt.where(Chat.id == filters.chat_id)
    if filters.status == "deleted":
        stmt = stmt.where(Entry.deleted_at.is_not(None))
    if filters.status == "edited":
        stmt = stmt.where(Entry.edits > 0)
    if filters.status == "live":
        stmt = stmt.where(Entry.deleted_at.is_(None))
    if filters.kind is not None:
        stmt = stmt.where(
            or_(
                Entry.kind == filters.kind,
                exists().where(
                    Revision.entry_id == Entry.id,
                    Revision.kind == filters.kind,
                ),
            )
        )
    if filters.media:
        stmt = stmt.where(exists().where(Revision.entry_id == Entry.id, Revision.kind.in_(MEDIA_KINDS)))
    if filters.start is not None:
        stmt = stmt.where(when >= filters.start)
    if filters.end is not None:
        stmt = stmt.where(when < filters.end)
    ordering = {"deleted": Entry.deleted_at, "edited": Entry.seen_at}.get(filters.status or "", when)
    return stmt.order_by(ordering.desc(), Entry.id.desc())


async def page(
    session: AsyncSession,
    stmt: Select[tuple[Entry, Chat]],
    offset: int,
    size: int,
) -> list[tuple[Entry, Chat]]:
    return [(e, c) for e, c in (await session.execute(stmt.offset(offset).limit(size))).tuples()]


async def matching_candidates(
    session: AsyncSession,
    stmt: Select[tuple[Entry, Chat]],
    kinds: tuple[Kind, ...] | None,
) -> AsyncGenerator[tuple[Entry, Chat, Revision], None]:
    joined = stmt.join(Revision, Revision.entry_id == Entry.id).add_columns(Revision)
    if kinds:
        joined = joined.where(Revision.kind.in_(kinds))
    rows = await session.stream(
        joined.order_by(
            Revision.at.desc(),
            Revision.update_id.desc(),
        ).execution_options(yield_per=25)
    )
    try:
        async for entry, chat, revision in rows.tuples():
            yield entry, chat, revision
    finally:
        await rows.close()


async def bytes_used(session: AsyncSession) -> int:
    sizes = [
        select(func.coalesce(func.sum(model.size), 0)).scalar_subquery() for model in (Revision, Attachment)
    ]
    return int(await session.scalar(select(sizes[0] + sizes[1])) or 0)


async def stats_of(session: AsyncSession, state: State, now: int) -> Stats:
    entries = visible(state, now).with_only_columns(Entry.id, Entry.deleted_at, Entry.edits).subquery()
    scope = select(entries.c.id)
    messages = await session.scalar(
        select(func.count(func.distinct(Revision.entry_id))).where(
            Revision.entry_id.in_(scope),
        )
    )
    deleted, edits = (
        await session.execute(
            select(
                func.count(entries.c.deleted_at),
                func.coalesce(func.sum(entries.c.edits), 0),
            )
        )
    ).one()
    attachments = await session.scalar(
        select(func.count(Attachment.id)).where(Attachment.entry_id.in_(scope))
    )
    chats, allowed_count = (
        await session.execute(
            select(
                func.count(Chat.id),
                func.count(Chat.consent_at).filter(
                    Chat.consent_policy == CONSENT_POLICY,
                    Chat.pending_erase == 0,
                ),
            )
        )
    ).one()
    return Stats(
        messages or 0, deleted, edits, attachments or 0, chats, allowed_count, await bytes_used(session)
    )


async def forget_entries(session: AsyncSession, chat_id: int | None = None) -> None:
    stmt = delete(Entry)
    if chat_id is not None:
        stmt = stmt.where(Entry.chat_id == chat_id)
    await session.execute(stmt)


async def count_entries(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count(Entry.id))) or 0)


async def database_size(session: AsyncSession) -> int:
    pages = await session.scalar(text("PRAGMA page_count"))
    size = await session.scalar(text("PRAGMA page_size"))
    return int(pages) * int(size)
