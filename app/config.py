import base64
import re
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    bot_token: SecretStr
    owner_id: int = Field(gt=0, lt=2**52)
    archive_key: SecretStr
    data_dir: Path = Path("data")
    app_timezone: str = "Europe/Moscow"
    max_archive_mib: int = Field(default=256, ge=1, le=2048)
    max_file_mib: int = Field(default=8, ge=1, le=19)
    min_free_mib: int = Field(default=100, ge=16, le=1024)
    max_records: int = Field(default=20000, ge=1, le=100000)

    @field_validator("bot_token")
    @classmethod
    def validate_token(cls, value: SecretStr) -> SecretStr:
        if not re.fullmatch(r"[1-9][0-9]{0,15}:[A-Za-z0-9_-]{20,}", value.get_secret_value()):
            raise ValueError("Некорректный формат BOT_TOKEN")
        return value

    @field_validator("archive_key")
    @classmethod
    def validate_key(cls, value: SecretStr) -> SecretStr:
        try:
            raw = base64.b64decode(value.get_secret_value(), altchars=b"-_", validate=True)
        except ValueError:
            raise ValueError("ARCHIVE_KEY должен быть ключом Base64") from None
        if len(raw) != 32:
            raise ValueError("ARCHIVE_KEY должен содержать 32 байта")
        return value

    @field_validator("app_timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError:
            raise ValueError("Укажите часовой пояс IANA") from None
        return value

    @property
    def bot_id(self) -> int:
        return int(self.bot_token.get_secret_value().split(":", 1)[0])

    @property
    def db_path(self) -> Path:
        return self.data_dir.resolve() / "revia.sqlite3"

    @property
    def db_url(self) -> URL:
        return URL.create("sqlite+aiosqlite", database=str(self.db_path))

    @property
    def backup_path(self) -> Path:
        return self.data_dir.resolve() / "revia-managed.bak"

    @property
    def staging_paths(self) -> tuple[Path, ...]:
        root = self.db_path.parent
        files = ("revia-backup.tmp", "revia-restore.tmp")
        return tuple(root / (name + suffix) for name in files for suffix in ("", "-journal"))
