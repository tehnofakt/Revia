from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

from app.archive import Version

TITLE = "<b>Revia</b>"
SLOGAN = "Your conversations. More possibilities."

POLICY = """<b>Конфиденциальность · Revia Private Alpha</b>

Владелец подключённого аккаунта ведёт частный архив согласованного личного чата. Только владелец видит этот архив. Telegram доставляет события в Revia. При запуске на Bothost зашифрованные данные размещаются в его инфраструктуре.

При согласии Revia хранит обычные сообщения, подписи, файлы и технические сведения о переписке, включая изменения и удаления. Владелец выбирает срок от 1 до 30 дней. Начальный срок — 7 дней. Контакты участников и статическая геопозиция требуют отдельного согласия.

Revia шифрует содержимое на диске и использует Telegram для интерфейса и показа архива владельцу. Просмотры создают отдельные сообщения в Telegram. Удаление данных Revia очищает его архив и управляемую копию. Сохранившиеся сообщения Telegram удаляются в Telegram.

Согласие добровольное. В /privacy можно отозвать его и удалить данные в любой момент. После отзыва новый архив возможен только при новом приглашении и новом согласии. По вопросам данных обращайтесь к владельцу чата, приславшему приглашение."""

CONNECT = """<b>Подключение Revia</b>

1. В @BotFather включите Secretary Mode для бота.
2. Откройте Telegram → Настройки → Автоматизация чатов.
3. Выберите этого бота и пункт «Только выбранные чаты». Укажите чаты, участники которых уже согласились.
4. Оставьте разрешения на действия от вашего имени выключенными.
5. В Revia откройте «Мои чаты», включите каждый согласованный чат и снимите общую паузу.

Перед включением чата проверьте, что в нём выключен таймер автоудаления."""

CONSENT = """<b>Согласие на архивирование</b>

Владелец приглашает вас разрешить хранение вашего личного чата с ним. В архиве будут обычные сообщения и вложения, включая прежние версии и записи об удалении. Срок выбирает владелец в пределах 1–30 дней. Доступ к архиву есть только у владельца.

Ознакомьтесь с политикой ниже. Согласие можно отозвать через /privacy. Контакты и геопозиция требуют отдельного разрешения."""

SENSITIVE = """<b>Контакты и геопозиция</b>

Дополнительное согласие разрешает хранить карточки контактов участников чата с номерами телефонов и статические геопозиции. Для них действует тот же срок хранения. В /privacy можно отозвать это разрешение и удалить эти данные, сохранив обычный архив."""

FILE_STATUS = {
    "limit": "Вложение недоступно · превышен лимит файла или хранилища.",
    "rate": "Вложение недоступно · Telegram ограничил загрузку.",
    "unavailable": "Вложение недоступно.",
}

RIGHT_LABELS = {
    "can_reply": "Ответы от имени аккаунта",
    "can_read_messages": "Отметка о прочтении",
    "can_delete_sent_messages": "Удаление отправленных ботом сообщений",
    "can_delete_outgoing_messages": "Удаление исходящих сообщений",
    "can_delete_all_messages": "Удаление всех сообщений",
    "can_edit_name": "Изменение имени",
    "can_edit_bio": "Изменение описания",
    "can_edit_profile_photo": "Изменение фото профиля",
    "can_edit_username": "Изменение имени пользователя",
    "can_change_gift_settings": "Настройки подарков",
    "can_view_gifts_and_stars": "Просмотр подарков и звёзд",
    "can_convert_gifts_to_stars": "Обмен подарков на звёзды",
    "can_transfer_and_upgrade_gifts": "Передача и улучшение подарков",
    "can_transfer_stars": "Перевод звёзд",
    "can_manage_stories": "Управление историями",
}


def bold(value: str) -> str:
    return f"<b>{escape(value)}</b>"


def clip(value: str, size: int) -> str:
    return value if len(value) <= size else value[: size - 1] + "…"


def when(at: int | None, tz: ZoneInfo) -> str:
    if at is None:
        return "—"
    return datetime.fromtimestamp(at, tz).strftime("%d.%m.%Y %H:%M")


def enabled(value: bool) -> str:
    return "Включено" if value else "Выключено"


def marker(value: bool) -> str:
    return "✓" if value else "○"


def display_bytes(size: int) -> str:
    for unit, factor in (("ГиБ", 1024**3), ("МиБ", 1024**2), ("КиБ", 1024)):
        if size >= factor:
            return f"{size / factor:.1f} {unit}"
    return f"{size} Б"


def snapshot(version: Version, limit: int = 1700) -> str:
    data = version.data
    lines = []
    if data.get("text"):
        lines.append(escape(clip(str(data["text"]), limit)))
    if "contact" in data:
        lines.extend([f"Контакт · {escape(str(data['contact']))}", escape(str(data["phone"]))])
    if "location" in data:
        lat, lon = data["location"]
        lines.append(f"Геопозиция · {lat:.6f}, {lon:.6f}")
    if "venue" in data:
        lines.append(escape(clip(str(data["venue"]), 80)))
    if version.has_file:
        lines.append(f"Вложение · {escape(clip(str(data.get('filename', 'Файл')), 80))}")
    elif error := data.get("file_status"):
        lines.append(FILE_STATUS.get(error, "Вложение недоступно."))
    if not lines:
        return "Текст отсутствует."
    return "\n".join(lines)
