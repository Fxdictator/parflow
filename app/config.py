from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    app_env: Literal["development", "test", "production"] = "development"
    dev_auth_bypass: bool = False
    database_url: str = "sqlite+aiosqlite:///./parflow.db"
    public_url: str = "http://127.0.0.1:8000"
    bot_mode: Literal["disabled", "polling", "webhook"] = "disabled"
    bot_token: SecretStr = SecretStr("")
    bot_username: str = ""
    mini_app_short_name: str = ""
    pilot_chat_id: int = 0
    webhook_secret: SecretStr = SecretStr("")
    session_secret: SecretStr = SecretStr("")
    telegram_client_id: str = ""
    telegram_client_secret: SecretStr = SecretStr("")
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from: str = ""
    receipt_font_path: str = ""

    @model_validator(mode="after")
    def check_configuration(self):
        self.public_url = self.public_url.rstrip("/")
        if self.pilot_chat_id > 0:
            raise ValueError("PILOT_CHAT_ID must be a negative Telegram group ID")
        if self.dev_auth_bypass and self.app_env != "development":
            raise ValueError("DEV_AUTH_BYPASS requires APP_ENV=development")
        if self.app_env == "production" and (
            not self.public_url.startswith("https://")
            or len(self.session_secret.get_secret_value()) < 32
            or not self.bot_token.get_secret_value()
        ):
            raise ValueError("Production requires HTTPS, BOT_TOKEN and a 32+ character SESSION_SECRET")
        if self.bot_mode != "disabled" and not (self.bot_token.get_secret_value() and self.bot_username):
            raise ValueError("An enabled bot requires BOT_TOKEN and BOT_USERNAME")
        if self.bot_mode == "webhook" and (
            not self.public_url.startswith("https://") or not self.webhook_secret.get_secret_value()
        ):
            raise ValueError("Webhook mode requires HTTPS and WEBHOOK_SECRET")
        return self

    def allows_chat(self, chat_id):
        return not self.pilot_chat_id or chat_id == self.pilot_chat_id

    @property
    def database_dsn(self):
        if self.database_url.startswith("mysql://"):
            return self.database_url.replace("mysql://", "mysql+asyncmy://", 1)
        if self.database_url.startswith("sqlite://"):
            return self.database_url.replace("sqlite://", "sqlite+aiosqlite://", 1)
        return self.database_url


@lru_cache
def get_settings():
    return Settings()
