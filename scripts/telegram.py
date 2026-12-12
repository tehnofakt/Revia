import argparse
import asyncio
import os
import secrets
from getpass import getpass
from pathlib import Path

from aiogram import Bot
from dotenv import dotenv_values
from filelock import FileLock

from app.workspace import Problem


async def discovery(bot: Bot) -> int:
    if (await bot.get_webhook_info()).url:
        raise Problem("Сначала снимите активный вебхук.")
    me = await bot.get_me()
    phrase = f"/start id_{secrets.token_urlsafe(8)}"
    print(f"Откройте @{me.username} и отправьте в личном чате ровно эту команду:\n{phrase}")
    print("Ожидание до двух минут.")
    offset = None
    async with asyncio.timeout(120):
        while True:
            batch = await bot.get_updates(offset=offset, allowed_updates=["message"], timeout=10)
            for item in batch:
                offset = item.update_id + 1
                message = item.message
                if (
                    message
                    and message.text == phrase
                    and message.chat.type == "private"
                    and message.from_user
                    and not message.from_user.is_bot
                    and message.chat.id == message.from_user.id
                    and not message.business_connection_id
                ):
                    return message.from_user.id


async def run(token: str, action: str) -> None:
    async with Bot(token) as bot:
        if action == "owner-id":
            user = await discovery(bot)
            print(f"OWNER_ID={user}")
        else:
            await bot.delete_webhook(drop_pending_updates=False)
            print("Вебхук отключён. Telegram сохранил очередь событий.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Подготовка нового бота Revia")
    parser.add_argument("command", choices=["owner-id", "clear-webhook"])
    args = parser.parse_args()
    local = dotenv_values()
    token = os.environ.get("BOT_TOKEN") or local.get("BOT_TOKEN") or getpass("BOT_TOKEN: ")
    path = Path(os.environ.get("DATA_DIR") or local.get("DATA_DIR") or "data").resolve()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with FileLock(str(path / "revia.lock"), timeout=0):
            asyncio.run(run(token.strip(), args.command))
    except Problem as exc:
        raise SystemExit(str(exc)) from None
    except TimeoutError:
        raise SystemExit("Команда не пришла за две минуты. Запустите проверку повторно.") from None
    except Exception as exc:
        raise SystemExit(f"Операция Telegram не выполнена ({type(exc).__name__}).") from None


if __name__ == "__main__":
    main()
