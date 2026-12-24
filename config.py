"""Configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _parse_int_set(raw: str) -> set[int]:
    result: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            result.add(int(cleaned))
        except ValueError:
            pass
    return result


def _parse_optional_int(raw: str) -> int | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except ValueError:
        return None


def _parse_bool(raw: str, default: bool = True) -> bool:
    cleaned = raw.strip().lower()
    if not cleaned:
        return default
    return cleaned in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    discord_token: str = ""
    admin_user_ids: set[int] = field(default_factory=set)
    guild_id: int | None = None
    verified_role_id: int | None = None
    command_prefix: str = "!"
    database_url: str = ""
    sqlite_path: str = "data/lego_master.db"
    enable_web_admin: bool = True
    port: int = 8080
    admin_username: str = "admin"
    admin_password: str = ""

    @property
    def use_postgres(self) -> bool:
        return self.database_url.startswith(("postgres://", "postgresql://"))

    def normalized_postgres_url(self) -> str:
        url = self.database_url
        # Railway sometimes supplies postgres:// which asyncpg prefers as postgresql://
        if url.startswith("postgres://"):
            return "postgresql://" + url[len("postgres://") :]
        return url

    def ensure_sqlite_dir(self) -> None:
        Path(self.sqlite_path).parent.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    return Settings(
        discord_token=os.getenv("DISCORD_TOKEN", "").strip(),
        admin_user_ids=_parse_int_set(os.getenv("ADMIN_USER_IDS", "")),
        guild_id=_parse_optional_int(os.getenv("GUILD_ID", "")),
        verified_role_id=_parse_optional_int(os.getenv("VERIFIED_ROLE_ID", "")),
        command_prefix=os.getenv("COMMAND_PREFIX", "!").strip() or "!",
        database_url=os.getenv("DATABASE_URL", "").strip(),
        sqlite_path=os.getenv("SQLITE_PATH", "data/lego_master.db").strip() or "data/lego_master.db",
        enable_web_admin=_parse_bool(os.getenv("ENABLE_WEB_ADMIN", "true"), default=True),
        port=int(os.getenv("PORT", "8080").strip() or "8080"),
        admin_username=os.getenv("ADMIN_USERNAME", "admin").strip() or "admin",
        admin_password=os.getenv("ADMIN_PASSWORD", "").strip(),
    )
