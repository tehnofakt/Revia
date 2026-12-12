import argparse
import asyncio
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from filelock import FileLock

from app.config import Settings
from app.db import database, migrate
from app.workspace import BACKUP_TTL, Problem, Workspace


class CorruptDatabase(Problem):
    pass


def open_readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def validate(db: sqlite3.Connection, identity: str) -> None:
    if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
        raise CorruptDatabase("SQLite сообщает о повреждении базы.")
    if db.execute("SELECT identity FROM state WHERE id = 1").fetchone() != (identity,):
        raise Problem("Снимок привязан к другому боту, владельцу или ключу.")
    if db.execute("SELECT 1 FROM chats WHERE pending_erase != 0 LIMIT 1").fetchone():
        raise Problem("Есть незавершённое удаление данных. Дождитесь очистки.")


async def prepare_backup(settings: Settings, *, check_space: bool = True) -> str:
    engine, sessions = database(settings)
    workspace = Workspace(settings, sessions)
    try:
        await workspace.initialize()
        await workspace.prune()
        if check_space and await workspace.disk_room() < settings.db_path.stat().st_size * 2:
            raise Problem("Недостаточно места для атомарного сохранения копии.")
        return workspace.identity
    finally:
        await engine.dispose()


def backup(settings: Settings) -> None:
    if not settings.db_path.is_file():
        raise Problem("Сначала запустите Revia, чтобы создать архив.")
    identity = asyncio.run(prepare_backup(settings))
    staged = settings.staging_paths[0]
    staged.unlink(missing_ok=True)
    try:
        with closing(open_readonly(settings.db_path)) as source, closing(sqlite3.connect(staged)) as target:
            validate(source, identity)
            source.backup(target)
            validate(target, identity)
        staged.replace(settings.backup_path)
    finally:
        staged.unlink(missing_ok=True)


def restore(settings: Settings) -> None:
    saved = settings.backup_path
    if not saved.is_file() or time.time() - saved.stat().st_mtime >= BACKUP_TTL:
        raise Problem("Нет действующей управляемой копии.")
    engine, sessions = database(settings)
    identity = Workspace(settings, sessions).identity

    async def close_engine() -> None:
        await engine.dispose()

    asyncio.run(close_engine())
    live = settings.db_path
    if live.exists():
        try:
            # SQLite may have to recover a hot journal before allowing a read.
            with closing(sqlite3.connect(live)) as current:
                validate(current, identity)
        except (sqlite3.DatabaseError, CorruptDatabase):
            pass
    if live.with_name(live.name + "-journal").exists():
        raise Problem("Остался журнал SQLite. Сначала дайте SQLite восстановить основной файл.")
    staged = settings.staging_paths[2]
    staged.unlink(missing_ok=True)
    try:
        with closing(open_readonly(saved)) as source, closing(sqlite3.connect(staged)) as target:
            validate(source, identity)
            source.backup(target)
            target.execute("UPDATE state SET paused=1, capture_after=? WHERE id=1", (int(time.time()),))
            target.execute("UPDATE chats SET enabled=0")
            target.commit()
            validate(target, identity)
        staged.replace(live)
        saved.unlink()
    finally:
        staged.unlink(missing_ok=True)


def main() -> None:
    if os.name == "posix":
        os.umask(0o077)
    parser = argparse.ArgumentParser(description="Офлайн-обслуживание Revia")
    parser.add_argument("command", choices=["migrate", "backup", "restore"])
    parser.add_argument("--replace", action="store_true", help="Разрешить замену SQLite при восстановлении")
    args = parser.parse_args()
    try:
        settings = Settings()
        settings.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with FileLock(str(settings.db_path.parent / "revia.lock"), timeout=0):
            if args.command == "migrate":
                migrate(settings)
            elif args.command == "backup":
                backup(settings)
            else:
                if not args.replace:
                    raise Problem("Для восстановления укажите --replace.")
                restore(settings)
                migrate(settings)
                asyncio.run(prepare_backup(settings, check_space=False))
    except Problem as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        raise SystemExit(f"Операция не выполнена ({type(exc).__name__}).") from None
    print("Операция завершена.")


if __name__ == "__main__":
    main()
