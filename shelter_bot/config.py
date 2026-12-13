from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    max_bot_token: SecretStr = SecretStr("")
    mode: Literal["polling", "webhook"] = "polling"
    database_url: str = "sqlite+aiosqlite:///./data/shelter.db"
    admin_ids: str = ""
    timezone: str = "Europe/Moscow"
    stale_days: int = Field(default=7, ge=1, le=365)
    booking_horizon_days: int = Field(default=60, ge=1, le=365)
    google_credentials_json: str = ""
    google_spreadsheet_id: str = ""
    vk_access_token: SecretStr = SecretStr("")
    vk_group_id: str = ""
    webhook_url: str = ""
    webhook_secret: SecretStr = SecretStr("")
    webhook_path: str = "/webhook"
    webhook_host: str = "127.0.0.1"
    webhook_port: int = Field(default=8080, ge=1, le=65535)
    log_dir: Path = Path("logs")
    backup_dir: Path = Path("backups")
    backup_keep_days: int = Field(default=14, ge=1)

    @property
    def admin_id_list(self) -> tuple[int, ...]:
        return tuple(int(item.strip()) for item in self.admin_ids.split(",") if item.strip())

    @property
    def vk_enabled(self) -> bool:
        return bool(self.vk_access_token.get_secret_value() and str(self.vk_group_id).strip())

    @model_validator(mode="after")
    def validate_runtime(self):
        ZoneInfo(self.timezone)
        if any(value <= 0 for value in self.admin_id_list):
            raise ValueError("ADMIN_IDS должны быть положительными MAX user_id")
        if not self.webhook_path.startswith("/") or "?" in self.webhook_path:
            raise ValueError("WEBHOOK_PATH должен быть URL-путём без параметров")
        if self.mode == "webhook":
            from urllib.parse import urlsplit

            url = urlsplit(self.webhook_url)
            if url.scheme != "https" or not url.hostname or url.query or url.fragment:
                raise ValueError("Для webhook нужен публичный HTTPS WEBHOOK_URL")
            if url.path != self.webhook_path:
                raise ValueError("Путь WEBHOOK_URL должен совпадать с WEBHOOK_PATH")
            if len(self.webhook_secret.get_secret_value()) < 32:
                raise ValueError("WEBHOOK_SECRET должен содержать минимум 32 символа")
        return self
