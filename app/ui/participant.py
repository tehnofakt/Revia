from html import escape

from app.ui.controls import Action, Rows, Screen, button, nav
from app.ui.copy import CONSENT, POLICY, SENSITIVE, bold
from app.workspace import INVITE_TTL, Problem, Workspace, consented, stamp


class ParticipantScreens:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    async def render(self, user_id: int, action: Action) -> Screen:
        if action.name == "policy":
            return Screen(POLICY, [nav(participant=True)])
        if action.name == "participant":
            return await self.home(user_id)
        chat = await self.workspace.participant(user_id)
        if chat is None or chat.id != action.args[0]:
            return await self.home(user_id)
        if action.name == "sensitive":
            return Screen(
                SENSITIVE,
                [
                    [button("Разрешаю хранение", "accept_sensitive", chat.id)],
                    [button("Открыть политику", "policy")],
                    nav(participant=True),
                ],
            )
        if action.name in {"withdraw", "withdraw_sensitive"}:
            all_data = action.name == "withdraw"
            title = "Отозвать согласие и удалить данные?" if all_data else "Удалить контакты и геопозиции?"
            desc = (
                "Архив и согласия этого чата будут удалены из Revia. Сохранение новых событий остановится."
                if all_data
                else "Revia удалит эти записи и прекратит их сохранение."
            )
            return Screen(
                f"{bold(title)}\n\n{desc}",
                [
                    [
                        button(
                            "Подтверждаю удаление", "delete_my" if all_data else "delete_sensitive", chat.id
                        )
                    ],
                    nav(participant=True),
                ],
            )
        try:
            if action.name in {"accept", "accept_sensitive"}:
                await self.workspace.accept(user_id, chat.id, sensitive=action.name == "accept_sensitive")
                return await self.home(user_id, "Согласие сохранено.")
            if action.name in {"delete_my", "delete_sensitive"}:
                sensitive = action.name == "delete_sensitive"
                await self.workspace.withdraw(user_id, chat.id, sensitive_only=sensitive)
                return await self.home(
                    user_id,
                    "Контакты и геопозиции удалены." if sensitive else "Данные чата удалены из Revia.",
                )
        except Problem as exc:
            return await self.home(user_id, str(exc))
        return await self.home(user_id)

    async def home(self, user_id: int, info: str = "") -> Screen:
        chat = await self.workspace.participant(user_id)
        rows: Rows
        if chat is None:
            body = (
                "<b>Revia · Управление согласием</b>\n\nПриглашений для вашего аккаунта пока нет. "
                "Если вы хотите дать согласие, попросите владельца добавить ваш Telegram ID."
            )
            rows = []
        elif chat.pending_erase:
            body = "<b>Данные удаляются</b>\n\nRevia закрыла доступ к записям и повторит очистку."
            rows = []
        elif consented(chat):
            body = (
                "<b>Управление согласием</b>\n\nОбычные сообщения · согласие действует\n"
                f"Контакты и геопозиция · {'разрешены' if chat.sensitive_at else 'выключены'}"
            )
            rows = [
                [button("Отозвать согласие и удалить данные", "withdraw", chat.id)],
                [
                    button("Удалить контакты и геопозиции", "withdraw_sensitive", chat.id)
                    if chat.sensitive_at
                    else button("Разрешить контакты и геопозицию", "sensitive", chat.id)
                ],
            ]
        elif stamp() < chat.invited_at + INVITE_TTL:
            body = CONSENT
            rows = [
                [button("Даю согласие", "accept", chat.id)],
                [button("Удалить приглашение", "withdraw", chat.id)],
            ]
        else:
            body = "<b>Срок приглашения истёк</b>\n\nПопросите владельца прислать новое приглашение."
            rows = [[button("Удалить приглашение", "withdraw", chat.id)]]
        if info:
            body += f"\n\n{escape(info)}"
        rows.append([button("Политика конфиденциальности", "policy")])
        if chat is None:
            rows.append([button("Мой Telegram ID", "id")])
        return Screen(body, rows)


PARTICIPANT_ACTIONS = {
    "participant",
    "policy",
    "id",
    "sensitive",
    "withdraw",
    "withdraw_sensitive",
    "accept",
    "accept_sensitive",
    "delete_my",
    "delete_sensitive",
}
