from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_ignore_empty=True, extra="ignore")

    api_key: SecretStr = Field(min_length=8)
    database_url: str = Field(default="sqlite+aiosqlite:///./triage.db", repr=False)
    log_level: str = "INFO"

    triage_profile: Literal["support", "personal"] = "support"
    mock_llm: bool = False
    groq_api_key: SecretStr | None = None
    groq_model: str = "openai/gpt-oss-20b"
    llm_timeout_seconds: float = Field(default=20.0, gt=0, le=60)
    llm_max_attempts: int = Field(default=3, ge=1, le=5)

    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None

    # Email checking is off unless both the address and the password are set.
    mail_address: str | None = None
    mail_app_password: SecretStr | None = None
    mail_host: str = "imap.gmail.com"
    mail_check_seconds: float = Field(default=180.0, ge=60)
    # Comma-separated. Emails containing any of these are ignored: not stored, not sent to the LLM.
    mail_skip: str = (
        "verification code,security code,login code,one-time,passcode,reset your password"
    )

    # Unfinished events untouched for this long are assumed lost and triaged again. Keep it well
    # above the slowest possible triage (attempts x (timeout + 45s backoff)).
    stale_after_seconds: float = Field(default=600.0, gt=0)
    recovery_interval_seconds: float = Field(default=60.0, gt=0)

    @field_validator("database_url")
    @classmethod
    def use_async_driver(cls, value: str) -> str:
        """Accept the plain URLs that hosting providers hand out."""
        url = make_url(value)
        if url.drivername in {"postgres", "postgresql"}:
            url = url.set(drivername="postgresql+asyncpg")
        elif url.drivername == "sqlite":
            url = url.set(drivername="sqlite+aiosqlite")

        if url.drivername == "postgresql+asyncpg":
            # These are libpq options: asyncpg calls sslmode "ssl" and has no channel_binding.
            query = dict(url.query)
            query.pop("channel_binding", None)
            if sslmode := query.pop("sslmode", None):
                query["ssl"] = sslmode
            url = url.set(query=query)
        elif url.drivername != "sqlite+aiosqlite":
            raise ValueError("DATABASE_URL must be a PostgreSQL or SQLite URL")
        return url.render_as_string(hide_password=False)

    @model_validator(mode="after")
    def check_integrations(self) -> Self:
        if not self.mock_llm and self.groq_api_key is None:
            raise ValueError("Set GROQ_API_KEY, or MOCK_LLM=true to run without it")
        if (self.telegram_bot_token is None) != (self.telegram_chat_id is None):
            raise ValueError("Set both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, or neither")
        if (self.mail_address is None) != (self.mail_app_password is None):
            raise ValueError("Set both MAIL_ADDRESS and MAIL_APP_PASSWORD, or neither")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
