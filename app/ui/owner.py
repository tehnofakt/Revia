from dataclasses import dataclass, replace
from html import escape
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app import __version__
from app import repository as repo
from app.archive import Archive, Hit
from app.models import Chat
from app.types import BITS, KINDS, LABELS, MEDIA_KINDS, RETENTION, ArchiveFilter, Kind, Plan
from app.ui.controls import Action, Button, Rows, Screen, button, go, nav, paging
from app.ui.copy import (
    CONNECT,
    POLICY,
    RIGHT_LABELS,
    SLOGAN,
    TITLE,
    bold,
    clip,
    display_bytes,
    enabled,
    marker,
    snapshot,
    when,
)
from app.workspace import INVITE_TTL, MIB, Workspace, consented, stamp

PAGE = 6


@dataclass(frozen=True)
class Listing:
    title: str
    filters: ArchiveFilter
    back: Action
    fixed_status: str | None = None
    fixed_chat: bool = False
    album: int | None = None


def default_listing(section: str) -> Listing:
    titles = {"deleted": "Удалённые", "edited": "Изменённые", "media": "Медиаархив", "search": "Поиск"}
    status = section if section in {"deleted", "edited"} else None
    return Listing(
        titles[section], ArchiveFilter(status=status, media=section == "media"), go("home"), status
    )


class OwnerScreens:
    def __init__(self, workspace: Workspace, archive: Archive) -> None:
        self.workspace = workspace
        self.archive = archive
        self.tz = ZoneInfo(workspace.settings.app_timezone)

    async def home(self) -> Screen:
        ws = self.workspace
        state = await ws.state()
        connection = ws.connection_view(state)
        async with ws.sessions() as session:
            active_chats = await session.scalar(
                select(func.count(Chat.id)).where(
                    Chat.enabled.is_(True),
                    Chat.consent_at.is_not(None),
                    Chat.timer_blocked.is_(False),
                    Chat.pending_erase == 0,
                )
            )
        active = connection.active and not state.paused and not ws.storage_problem and bool(active_chats)
        body = [
            TITLE,
            SLOGAN,
            "",
            f"Подключение · {'Активно' if connection.active else 'Не подключено'}",
            f"Архивирование · {enabled(active)}",
            f"Тариф · {Plan.FOUNDER}",
        ]
        if state.connection is None:
            body.extend(["", "Чтобы начать, откройте «Подключение и помощь»."])
        if ws.storage_problem:
            body.extend(["", "Приостановлено из-за ошибки удаления управляемой копии."])
        return Screen(
            "\n".join(body),
            [
                [button("Удалённые", "section", "deleted"), button("Изменённые", "section", "edited")],
                [button("Медиаархив", "section", "media"), button("Поиск", "section", "search")],
                [button("Мои чаты", "chats", 0), button("Статистика", "stats")],
                [button("Настройки", "settings"), button("Профиль", "profile")],
                [button("Подключение и помощь", "connection")],
            ],
        )

    async def connection(self, username: str) -> Screen:
        ws = self.workspace
        state = await ws.state()
        view = ws.connection_view(state)
        async with ws.sessions() as session:
            configured = await session.scalar(select(func.count(Chat.id))) or 0
            active = await session.scalar(select(func.count(Chat.id)).where(Chat.enabled.is_(True))) or 0
        body = (
            f"<b>Подключение и помощь</b>\n\n"
            f"Бот · @{escape(username)}\n"
            f"Статус · {'Активно' if view.active else 'Не подключено'}\n"
            f"Подключено · {when(view.date, self.tz)}\n"
            f"Получение событий · {'Доступно для выбранных чатов' if view.active else 'Недоступно'}\n"
            f"Права на действия от имени аккаунта · {view.other_rights} выдано, требуется 0\n"
            f"Архивирование · {enabled(view.active and not state.paused and active > 0 and not ws.storage_problem)}\n"
            f"Чаты настроены · {configured}\n\n"
            f"{view.reason}\n\n{CONNECT}"
        )
        return Screen(
            body, [[button("Проверить подключение", "refresh")], [button("Мои чаты", "chats", 0)], nav()]
        )

    def profile(self) -> Screen:
        return Screen(
            f"<b>Профиль</b>\n\nВладелец · <code>{self.workspace.settings.owner_id}</code>\n"
            f"Тариф · {Plan.FOUNDER} · бессрочно\n"
            f"Доступ · Private Alpha\nВерсия · {__version__}",
            [nav()],
        )

    async def stats(self, storage: bool = False) -> Screen:
        ws = self.workspace
        async with ws.sessions() as session:
            state = await repo.state_of(session)
            stats = await repo.stats_of(session, state, stamp())
            size = await repo.database_size(session)
            records = await repo.count_entries(session)
            active = await session.scalar(
                select(func.count(Chat.id)).where(
                    Chat.enabled.is_(True),
                    Chat.consent_at.is_not(None),
                )
            )
        if storage:
            return Screen(
                f"<b>Хранилище</b>\n\nЗашифрованные данные · {display_bytes(stats.bytes_used)} "
                f"из {display_bytes(ws.settings.max_archive_mib * MIB)}\n"
                f"Размер файла SQLite · {display_bytes(size)}\n"
                f"Записи · {records} из {ws.settings.max_records}\n"
                f"Сообщения с содержимым · {stats.messages}\nМедиафайлы · {stats.attachments}\n"
                f"Предельный срок · {state.retention} дн.\n"
                "Автоочистка · при запуске и затем каждую минуту.",
                [
                    [button("Срок хранения", "retention", None)],
                    [button("Очистить архив", "confirm", "clear", None)],
                    nav(go("settings")),
                ],
            )
        return Screen(
            f"<b>Статистика</b>\n\nСообщения в архиве · {stats.messages}\n"
            f"Удаления · {stats.deleted}\nИзменения · {stats.edits}\n"
            f"Архивные медиафайлы · {stats.attachments}\n"
            f"Подключённые аккаунты · {int(ws.connection_view(state).active)}\n"
            f"Чаты · {stats.chats} настроено, {stats.allowed} согласовано, {active or 0} включено\n"
            f"Зашифрованные данные · {display_bytes(stats.bytes_used)}\n"
            f"Последнее архивное событие · {when(state.last_event, self.tz)}\nВерсия · {__version__}",
            [nav()],
        )

    async def chats(self, page: int, listing: Listing | None = None) -> Screen:
        ws = self.workspace
        async with ws.sessions() as session:
            stmt = select(Chat).order_by(Chat.id)
            if listing is not None:
                stmt = stmt.where(Chat.consent_at.is_not(None))
            chats = list(await session.scalars(stmt.offset(page * PAGE).limit(PAGE + 1)))
        body = "<b>Чат для фильтра</b>" if listing else "<b>Мои чаты</b>"
        rows: Rows = []
        if not chats:
            body += (
                "\n\nСогласованных чатов пока нет."
                if listing
                else "\n\nДобавьте собеседника по Telegram ID и отправьте ему приглашение."
            )
        for chat in chats[:PAGE]:
            if listing:
                choice = replace(listing, filters=replace(listing.filters, chat_id=chat.id))
                rows.append([button(ws.label(chat), "filters", choice)])
            else:
                status = "✓" if chat.enabled else "○"
                rows.append([button(f"{status} {ws.label(chat)}", "chat", chat.id, page)])
        if listing:
            rows.append(
                [
                    button(
                        "Все чаты",
                        "filters",
                        replace(listing, filters=replace(listing.filters, chat_id=None)),
                    )
                ]
            )
            rows.append(paging("pick_chat", page, len(chats) > PAGE, listing))
            rows.append(nav(go("filters", listing)))
        else:
            rows.append(paging("chats", page, len(chats) > PAGE))
            rows.append([button("Добавить чат", "prompt", "invite", None)])
            rows.append(nav())
        return Screen(body, rows)

    async def chat(self, chat_id: int, username: str, page: int = 0, info: str = "") -> Screen:
        ws = self.workspace
        async with ws.sessions() as session:
            chat = await session.get(Chat, chat_id)
            state = await repo.state_of(session)
        if chat is None:
            return Screen("<b>Чат удалён</b>", [nav(go("chats", page))])
        allowed = consented(chat)
        days = min(state.retention, chat.retention or state.retention)
        label = (
            "Согласие получено"
            if allowed
            else ("Ожидает согласия" if stamp() < chat.invited_at + INVITE_TTL else "Приглашение истекло")
        )
        status = "Пауза · таймер автоудаления Telegram" if chat.timer_blocked else enabled(chat.enabled)
        body = (
            f"{bold(ws.label(chat))}\n\nАрхивирование · {status}\n"
            f"Согласие · {label}\nКонтакты и геопозиция · "
            f"{'разрешены собеседником' if chat.sensitive_at else 'без согласия'}\n"
            f"Уведомления · {enabled(chat.notify)}\nСрок хранения · {days} дн."
        )
        if info:
            body += f"\n\n{escape(info)}"
        rows: Rows = []
        if not allowed or not chat.sensitive_at:
            body += (
                "\n\nСобеседник открывает этот личный чат с ботом и выбирает разрешения. "
                "Ссылка действует для указанного Telegram ID."
            )
            rows.append(
                [
                    Button(
                        "Поделиться приглашением",
                        url=(
                            f"https://t.me/share/url?url=https%3A%2F%2Ft.me%2F{username}%3Fstart%3Dconsent"
                        ),
                    )
                ]
            )
        if allowed:
            rows.append(
                [
                    button(
                        "Выключить архив" if chat.enabled else "Включить архив",
                        "confirm",
                        "disable" if chat.enabled else "enable",
                        chat_id,
                    ),
                    button(f"{marker(chat.notify)} Уведомления", "chat_action", "notify", chat_id),
                ]
            )
            listing = Listing(
                "История чата", ArchiveFilter(chat_id=chat.id), go("chat", chat.id, page), fixed_chat=True
            )
            rows.extend(
                [
                    [button("История чата", "list", listing, 0)],
                    [
                        button("Типы сообщений", "types", chat.id),
                        button("Срок хранения", "retention", chat.id),
                    ],
                    [button("Очистить данные чата", "confirm", "clear_chat", chat.id)],
                ]
            )
        rows.append([button("Удалить чат из Revia", "confirm", "remove", chat_id)])
        rows.append(nav(go("chats", page)))
        return Screen(body, rows)

    async def settings(self) -> Screen:
        state = await self.workspace.state()
        body = "<b>Настройки</b>\n\nСбор новых сообщений · " + ("на паузе" if state.paused else "разрешён")
        return Screen(
            body,
            [
                [button("Уведомления", "notices"), button("Архивирование", "types", None)],
                [button("Хранилище", "storage"), button("Конфиденциальность", "privacy")],
                [
                    button(
                        "Возобновить архивирование" if state.paused else "Приостановить архивирование",
                        "confirm",
                        "resume" if state.paused else "pause",
                        None,
                    )
                ],
                nav(),
            ],
        )

    async def notifications(self, info: str = "") -> Screen:
        state = await self.workspace.state()
        options = [
            ("Удаления · мгновенно", "deleted", state.notify_deleted),
            ("Изменения · мгновенно", "edited", state.notify_edited),
            ("Проблемы подключения", "connection", state.notify_connection),
            ("Тихий режим", "quiet", state.quiet),
        ]
        body = (
            "<b>Уведомления</b>\n\nКогда мгновенные уведомления выключены, события видны в архиве. "
            "Тихий режим отправляет уведомления без звука."
        )
        if info:
            body += f"\n\n{escape(info)}"
        return Screen(
            body,
            [[button(f"{marker(value)} {label}", "toggle_notice", key)] for label, key, value in options]
            + [nav(go("settings"))],
        )

    async def types(self, chat_id: int | None) -> Screen:
        async with self.workspace.sessions() as session:
            target = await repo.state_of(session) if chat_id is None else await session.get(Chat, chat_id)
        if target is None:
            return Screen("<b>Чат удалён</b>", [nav(go("chats", 0))])
        rows = [
            [
                button(
                    f"{marker(bool(target.types & BITS[kind]))} {LABELS[kind]}",
                    "toggle_type",
                    chat_id,
                    kind,
                )
                for kind in KINDS[idx : idx + 2]
            ]
            for idx in range(0, len(KINDS), 2)
        ]
        back = go("settings") if chat_id is None else go("chat", chat_id, 0)
        return Screen(
            "<b>Типы сообщений</b>\n\nТип должен быть включён и здесь, и в настройках чата. "
            "Контакты и геопозиция требуют отдельного согласия собеседника.",
            rows + [nav(back)],
        )

    async def retention(self, chat_id: int | None) -> Screen:
        async with self.workspace.sessions() as session:
            state = await repo.state_of(session)
            chat = await session.get(Chat, chat_id) if chat_id is not None else None
        if chat_id is not None and chat is None:
            return Screen("<b>Чат удалён</b>", [nav(go("chats", 0))])
        current = chat.retention if chat else state.retention
        rows = [
            [
                button(f"{marker(current == days)} {days} дн.", "set_days", chat_id, days)
                for days in RETENTION
            ]
        ]
        if chat:
            rows.append(
                [button(f"{marker(current is None)} Как в общих настройках", "set_days", chat_id, None)]
            )
        back = go("chat", chat_id, 0) if chat else go("storage")
        return Screen(
            "<b>Срок хранения</b>\n\nОбщий срок ограничивает все чаты. Сокращение срока сразу "
            "удаляет записи за пределами нового периода.",
            rows + [nav(back)],
        )

    async def privacy(self) -> Screen:
        ws = self.workspace
        state = await ws.state()
        view = ws.connection_view(state)
        rights = "\n".join(
            f"• {escape(RIGHT_LABELS.get(permission, permission))}" for permission in view.permissions
        )
        permissions = f"Выданные права на действия\n{rights}" if rights else "Права на действия не выданы."
        return Screen(
            f"<b>Конфиденциальность</b>\n\nДоступ Telegram · {'Активен' if view.active else 'Отсутствует'}\n"
            f"{permissions}\n\n"
            "Обычный архив и чувствительные типы требуют согласия собеседника.",
            [
                [button("Управление согласиями", "chats", 0)],
                [button("Политика конфиденциальности", "policy", False)],
                [button("Приостановить архивирование", "confirm", "pause", None)],
                [button("Удалить все данные Revia", "confirm", "clear_all", None)],
                nav(go("settings")),
            ],
        )

    async def listing(self, listing: Listing, page: int, info: str = "") -> Screen:
        hits, more = await (
            self.archive.album(listing.album, page, PAGE)
            if listing.album is not None
            else self.archive.find(listing.filters, page, PAGE)
        )
        body = [bold(listing.title)]
        if listing.filters.query:
            body.extend(["", f"Запрос · {escape(clip(listing.filters.query, 90))}"])
        if not hits:
            body.extend(["", "Здесь пока нет записей по заданным условиям."])
        rows: Rows = []
        for hit in hits:
            self._card(body, rows, hit, listing, page)
        if info:
            body.extend(["", escape(info)])
        rows.append(paging("list", page, more, listing))
        if listing.album is None:
            rows.append([button("Фильтры", "filters", listing)])
            if listing.title == "Поиск":
                rows.append([button("Ввести запрос", "prompt", "query", listing)])
        rows.append(nav(listing.back))
        return Screen("\n".join(body), rows)

    def _card(self, body: list[str], rows: Rows, hit: Hit, listing: Listing, page: int) -> None:
        entry = hit.entry
        label = LABELS[hit.version_kind or Kind(entry.kind)]
        when_value = (
            entry.deleted_at if listing.fixed_status == "deleted" else entry.sent_at or entry.seen_at
        )
        meta = f"{label} · {when(when_value, self.tz)}"
        body.extend(["", f"{bold(hit.label)} · {escape(meta)}"])
        if hit.snippet:
            body.append(escape(hit.snippet))
        if entry.sent_at is None:
            body.append("Содержимое недоступно.")
        rows.append(
            [
                button(
                    clip(f"{hit.label} · {label} · {when(when_value, self.tz)}", 62),
                    "record",
                    entry.id,
                    go("list", listing, page),
                    hit.version_id,
                    listing.filters.status == "edited",
                )
            ]
        )

    async def filters(self, listing: Listing) -> Screen:
        f = listing.filters
        statuses = {"live": "В переписке", "deleted": "Удалённые", "edited": "Изменённые"}
        chat_label = "Все чаты"
        if f.chat_id:
            async with self.workspace.sessions() as session:
                chat = await session.get(Chat, f.chat_id)
                chat_label = self.workspace.label(chat) if chat else "Чат удалён"
        interval = "Любой"
        if f.start is not None and f.end is not None:
            interval = f"{when(f.start, self.tz)[:10]} — {when(f.end - 1, self.tz)[:10]}"
        type_label = LABELS[f.kind] if f.kind else "Все типы"
        body = (
            f"<b>Фильтры</b>\n\nЧат · {escape(chat_label)}\nТип · {type_label}\n"
            f"Период · {interval}\nСтатус · {statuses.get(f.status or '', 'Любой')}"
        )
        rows: Rows = [[button("Тип", "pick_kind", listing), button("Период", "prompt", "dates", listing)]]
        if not listing.fixed_chat:
            rows.append([button("Чат", "pick_chat", listing, 0)])
        if not listing.fixed_status:
            choices = list(statuses.items())
            rows.extend(
                [
                    [
                        button(name, "filters", replace(listing, filters=replace(f, status=key)))
                        for key, name in group
                    ]
                    for group in (choices[:2], choices[2:] + [(None, "Любой статус")])
                ]
            )
        if f.start is not None or f.query:
            rows.append(
                [
                    button(
                        "Сбросить период и запрос",
                        "filters",
                        replace(listing, filters=replace(f, start=None, end=None, query="")),
                    )
                ]
            )
        rows.extend([[button("Показать записи", "list", listing, 0)], nav(go("list", listing, 0))])
        return Screen(body, rows)

    def pick_kind(self, listing: Listing) -> Screen:
        f = listing.filters
        kinds = MEDIA_KINDS if f.media else KINDS + (Kind.UNKNOWN,)
        rows = [
            [
                button(LABELS[kind], "filters", replace(listing, filters=replace(f, kind=kind)))
                for kind in kinds[offset : offset + 2]
            ]
            for offset in range(0, len(kinds), 2)
        ]
        rows.append([button("Все типы", "filters", replace(listing, filters=replace(f, kind=None)))])
        return Screen("<b>Тип сообщений</b>", rows + [nav(go("filters", listing))])

    async def record(
        self,
        entry_id: int,
        back: Action,
        revision_id: int | None = None,
        comparison: bool = False,
        info: str = "",
    ) -> Screen:
        record = await self.archive.record(entry_id, revision_id)
        if record is None:
            return Screen(
                "<b>Запись недоступна</b>\n\nСрок мог истечь или согласие было отозвано.", [nav(back)]
            )
        entry, versions = record.entry, record.versions
        title = (
            "Сообщение изменено"
            if comparison
            else ("Сообщение удалено" if entry.deleted_at else "Запись архива")
        )
        body = [
            bold(title),
            "",
            f"Чат · {escape(record.label)}",
            f"Отправлено · {when(entry.sent_at, self.tz)}",
        ]
        if entry.deleted_at:
            body.append(f"Удаление зафиксировано · {when(entry.deleted_at, self.tz)}")
        rows: Rows = []
        if versions:
            idx = next((idx for idx, v in enumerate(versions) if v.id == revision_id), len(versions) - 1)
            current = versions[idx]
            body.extend([f"Тип · {LABELS[current.kind]}", f"Версия · {idx + 1} из {len(versions)}"])
            body.append(f"Автор · {'Владелец' if current.data.get('author') == 'owner' else 'Собеседник'}")
            if current.edited:
                body.append(f"Изменено · {when(current.at, self.tz)}")
            if comparison:
                before = snapshot(versions[idx - 1], 630) if idx > 0 else "Предыдущая версия недоступна."
                body.extend(["", "<b>До</b>", before, "", "<b>После</b>", snapshot(current, 630)])
                rows.append([button("Открыть запись", "record", entry.id, back, current.id, False)])
            else:
                body.extend(["", snapshot(current)])
                if current.edited:
                    rows.append([button("Сравнить версии", "record", entry.id, back, current.id, True)])
            moves = [
                button(label, "record", entry.id, back, versions[new].id, comparison)
                for label, new in (("‹ Версия", idx - 1), ("Версия ›", idx + 1))
                if 0 <= new < len(versions)
            ]
            rows.extend([moves, [button("Все версии", "versions", entry.id, back, 0)]])
            if not comparison:
                media = (
                    [button("Открыть вложение", "file", entry.id, current.id, back)]
                    if current.has_file
                    else []
                )
                if current.data.get("text"):
                    media.append(button("Текст с форматированием", "formatted", entry.id, current.id, back))
                rows.append(media)
            if record.reply_id:
                rows.append(
                    [
                        button(
                            "Сообщение, на которое ответили",
                            "record",
                            record.reply_id,
                            go("record", entry.id, back, current.id, comparison),
                        )
                    ]
                )
            elif current.data.get("reply"):
                body.append("Сообщение, на которое ответили, недоступно.")
        else:
            body.extend(["", "Содержимое недоступно."])
        if record.album:
            rows.append(
                [
                    button(
                        "Медиаальбом",
                        "list",
                        Listing(
                            "Медиаальбом", ArchiveFilter(), go("record", entry.id, back), album=entry.id
                        ),
                        0,
                    )
                ]
            )
        if info:
            body.extend(["", escape(info)])
        return Screen("\n".join(body), rows + [nav(back)])

    async def versions(self, entry_id: int, back: Action, page: int) -> Screen:
        record = await self.archive.record(entry_id)
        parent = go("record", entry_id, back)
        if record is None:
            return Screen("<b>Запись недоступна</b>", [nav(back)])
        rows = [
            [
                button(
                    f"{idx + 1} · {when(v.at, self.tz)} · {LABELS[v.kind]}",
                    "record",
                    entry_id,
                    go("versions", entry_id, back, page),
                    v.id,
                    False,
                )
            ]
            for idx, v in enumerate(record.versions)
            if page * PAGE <= idx < (page + 1) * PAGE
        ]
        rows.extend(
            [
                paging("versions", page, len(record.versions) > (page + 1) * PAGE, entry_id, back),
                nav(parent),
            ]
        )
        return Screen(f"<b>Все версии</b>\n\nЧат · {escape(record.label)}", rows)

    def policy(self) -> Screen:
        return Screen(POLICY, [nav(go("privacy"))])


def prompt(kind: str, listing: Listing | None, error: str = "") -> Screen:
    messages = {
        "invite": (
            "Добавить чат",
            "Введите Telegram ID и название через пробел.\n<code>123456789 Рабочий чат</code>"
            "\n\nСобеседник может узнать свой ID командой /id в этом боте.",
        ),
        "query": (
            "Искать текст или подпись",
            "Введите от 1 до 100 знаков. Поиск проверяет доступные версии.",
        ),
        "dates": (
            "Период",
            "Введите начальную и конечную дату через пробел. Обе даты включительно.\n"
            "<code>01.12.2026 12.12.2026</code>",
        ),
    }
    title, description = messages[kind]
    parent = (
        go("chats", 0)
        if listing is None
        else (go("filters", listing) if kind == "dates" else go("list", listing, 0))
    )
    if error:
        description += f"\n\n{escape(error)}"
    return Screen(f"{bold(title)}\n\n{description}", [nav(parent)])


def confirm(command: str, chat_id: int | None) -> Screen:
    entries: dict[str, tuple[str, str, Action]] = {
        "clear": (
            "Очистить архив?",
            "Сообщения, версии и файлы будут удалены. Сбор встанет на паузу.",
            go("storage"),
        ),
        "clear_all": (
            "Удалить все данные Revia?",
            "Будут удалены архив, согласия и настройки. "
            "Отключите бота в настройках Telegram, если хотите разорвать подключение.",
            go("privacy"),
        ),
        "clear_chat": (
            "Очистить данные чата?",
            "Записи и вложения будут удалены. Сбор для чата остановится.",
            go("chat", chat_id, 0),
        ),
        "remove": (
            "Удалить чат из Revia?",
            "Согласие, настройки и архив этого чата будут удалены.",
            go("chat", chat_id, 0),
        ),
        "enable": (
            "Включить архив чата?",
            "Подтвердите, что автоудаление в чате Telegram отключено.",
            go("chat", chat_id, 0),
        ),
        "disable": (
            "Выключить архив чата?",
            "Сбор новых сообщений остановится. Записи истекут в свой срок.",
            go("chat", chat_id, 0),
        ),
        "pause": (
            "Поставить сбор на паузу?",
            "Новые события перестанут сохраняться во всех чатах.",
            go("settings"),
        ),
        "resume": (
            "Возобновить архивирование?",
            "Сбор продолжится в подключённых и согласованных чатах.",
            go("settings"),
        ),
    }
    title, detail, parent = entries[command]
    return Screen(
        f"{bold(title)}\n\n{escape(detail)}",
        [[button("Подтвердить", "apply", command, chat_id)], nav(parent)],
    )


def result(message: str, back: Action, rows: list[list[Button]] | None = None) -> Screen:
    return Screen(bold(message), (rows or []) + [nav(back)])
