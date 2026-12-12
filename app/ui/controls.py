import secrets
from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


@dataclass(frozen=True)
class Action:
    name: str
    args: tuple[Any, ...] = ()


def go(name: str, *args: Any) -> Action:
    return Action(name, args)


@dataclass(frozen=True)
class Button:
    label: str
    action: Action | None = None
    url: str | None = None


def button(label: str, name: str, *args: Any) -> Button:
    return Button(label, go(name, *args))


Rows = list[list[Button]]


@dataclass(frozen=True)
class Screen:
    text: str
    rows: Rows


@dataclass(frozen=True)
class Keyboard:
    issued: float
    actions: dict[str, Action]


class Controls:
    def __init__(self) -> None:
        self.active: OrderedDict[tuple[int, int], Keyboard] = OrderedDict()

    def take(self, user_id: int, message_id: int, token: str) -> Action | None:
        key = (user_id, message_id)
        keyboard = self.active.get(key)
        if keyboard is None:
            return None
        if monotonic() - keyboard.issued >= 1800:
            self.active.pop(key)
            return None
        action = keyboard.actions.get(token)
        if action:
            self.active.pop(key)
        return action

    async def show(
        self,
        bot: Bot,
        user_id: int,
        screen: Screen,
        anchor: int | None = None,
        *,
        silent: bool = True,
    ) -> int:
        buttons: list[list[InlineKeyboardButton]] = []
        actions = {}
        for row in screen.rows:
            markup_row = []
            for btn in row:
                if btn.action:
                    token = "r:" + secrets.token_urlsafe(15)
                    actions[token] = btn.action
                    markup_row.append(InlineKeyboardButton(text=btn.label, callback_data=token))
                elif btn.url:
                    markup_row.append(InlineKeyboardButton(text=btn.label, url=btn.url))
            if markup_row:
                buttons.append(markup_row)
        keyboard = InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None
        if anchor is not None:
            self.active.pop((user_id, anchor), None)
            try:
                await bot.edit_message_text(
                    screen.text,
                    chat_id=user_id,
                    message_id=anchor,
                    reply_markup=keyboard,
                    parse_mode="HTML",
                    link_preview_options=NO_PREVIEW,
                )
            except TelegramBadRequest:
                anchor = None
        if anchor is None:
            msg = await bot.send_message(
                user_id,
                screen.text,
                reply_markup=keyboard,
                parse_mode="HTML",
                link_preview_options=NO_PREVIEW,
                protect_content=True,
                disable_notification=silent,
            )
            anchor = msg.message_id
        if actions:
            self.active[(user_id, anchor)] = Keyboard(monotonic(), actions)
            if len(self.active) > 160:
                self.active.popitem(last=False)
        return anchor


def nav(back: Action | None = None, *, participant: bool = False) -> list[Button]:
    home = "participant" if participant else "home"
    return [Button("‹ Назад", back or go(home)), button("Главное меню", home)]


def paging(action: str, page: int, more: bool, *args: Any) -> list[Button]:
    row = []
    if page > 0:
        row.append(button("‹ Предыдущая", action, *args, page - 1))
    if more:
        row.append(button("Следующая ›", action, *args, page + 1))
    return row
