import asyncio
import logging
import os
from contextlib import suppress
from logging.handlers import RotatingFileHandler

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError
from aiogram.types import BotCommand
from filelock import FileLock
from pydantic import ValidationError

from app.config import Settings
from app.db import database, migrate
from app.handlers import Revia
from app.telegram import refresh_connection
from app.workspace import Problem, Workspace

log = logging.getLogger("revia.main")


def logs(settings: Settings) -> None:
    for library in ("aiogram", "aiohttp", "sqlalchemy"):
        external = logging.getLogger(library)
        external.addHandler(logging.NullHandler())
        external.propagate = False
    root = logging.getLogger("revia")
    root.propagate = False
    root.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    output = logging.StreamHandler()
    output.setFormatter(formatter)
    rotating = RotatingFileHandler(
        settings.db_path.parent / "revia.log", maxBytes=256 * 1024, backupCount=2, encoding="utf-8"
    )
    rotating.setFormatter(formatter)
    root.addHandler(output)
    root.addHandler(rotating)


async def maintenance(revia: Revia) -> None:
    while True:
        await asyncio.sleep(60)
        async with revia.workspace.lock:
            try:
                await revia.workspace.prune()
                reason = await refresh_connection(revia.bot, revia.workspace)
                if reason:
                    await revia.notice_connection(reason)
            except Exception as exc:
                log.error("Ошибка фоновой проверки (%s).", type(exc).__name__)


async def run(settings: Settings) -> None:
    engine, sessions = database(settings)
    workspace = Workspace(settings, sessions)
    bot = Bot(settings.bot_token.get_secret_value(), session=AiohttpSession(timeout=35))
    try:
        await workspace.initialize()
        await workspace.prune()
        for attempt in range(3):
            try:
                me = await bot.get_me(request_timeout=10)
                hook = await bot.get_webhook_info(request_timeout=10)
                break
            except TelegramNetworkError:
                if attempt == 2:
                    raise
                await asyncio.sleep(2**attempt)
        if hook.url:
            raise Problem("Для бота активен вебхук. Уберите его перед запуском long polling.")
        if me.id != settings.bot_id or not me.username:
            raise Problem("Telegram вернул некорректный профиль бота.")
        if not me.can_connect_to_business:
            log.info("В BotFather нужно включить Secretary Mode.")
        with suppress(TelegramAPIError):
            await bot.set_my_commands(
                [
                    BotCommand(command="start", description="Главное меню"),
                    BotCommand(command="privacy", description="Конфиденциальность и согласие"),
                    BotCommand(command="id", description="Мой Telegram ID"),
                    BotCommand(command="help", description="Помощь"),
                ],
                request_timeout=8,
            )
        revia = Revia(bot, me.username, workspace)
        reason = await refresh_connection(bot, workspace)
        if reason:
            await revia.notice_connection(reason)
        dp = revia.dispatcher()
        task = asyncio.create_task(maintenance(revia))
        log.info("Revia запущена.")
        try:
            await dp.start_polling(
                bot,
                allowed_updates=dp.resolve_used_update_types(),
                polling_timeout=20,
                handle_as_tasks=False,
                close_bot_session=False,
            )
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await revia.preview.clear(bot, settings.owner_id)
            log.info("Revia остановлена.")
    finally:
        await bot.session.close()
        await engine.dispose()


def main() -> None:
    if os.name == "posix":
        os.umask(0o077)
    try:
        settings = Settings()
    except ValidationError as exc:
        fields = ", ".join(
            sorted({str(item["loc"][0]).upper() for item in exc.errors(include_input=False)})
        )
        raise SystemExit(f"Проверьте переменные окружения: {fields}.") from None
    try:
        settings.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        logs(settings)
        with FileLock(str(settings.db_path.parent / "revia.lock"), timeout=0):
            migrate(settings)
            asyncio.run(run(settings))
    except KeyboardInterrupt:
        return
    except Problem as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        log.error(
            "Запуск невозможен (%s). Проверьте конфигурацию, сеть и блокировку хранилища.",
            type(exc).__name__,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
