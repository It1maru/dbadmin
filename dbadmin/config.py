import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


class ConfigError(Exception):
    """Ошибка в настройках (например, нет переменной в .env)."""


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    dbname: str
    user: str
    password: str
    backup_dir: Path
    backup_keep: int
    pg_container: str = ""
    backup_cron: str = "0 2 * * *"
    alert_channel: str = "log"
    telegram_token: str = ""
    telegram_chat_id: str = ""
    alert_interval_minutes: int = 5
    alert_disk_percent: int = 85
    alert_backup_max_age_hours: int = 24
    alert_slow_query_seconds: int = 300
    alert_cooldown_minutes: int = 30
    disk_path: str = ""


def _required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ConfigError(f"В файле .env не задана переменная {name}")
    return value


def _int(name: str, default: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"В .env переменная {name} должна быть целым числом, а не «{raw}»") from None


def get_settings() -> Settings:
    return Settings(
        host=os.getenv("DB_HOST", "localhost"),
        port=_int("DB_PORT", 5432),
        dbname=_required("DB_NAME"),
        user=_required("DB_ADMIN_USER"),
        password=_required("DB_ADMIN_PASSWORD"),
        backup_dir=ROOT / os.getenv("BACKUP_DIR", "backups"),
        backup_keep=_int("BACKUP_KEEP", 7),
        pg_container=os.getenv("PG_CONTAINER", ""),
        backup_cron=os.getenv("BACKUP_CRON", "0 2 * * *"),
        alert_channel=os.getenv("ALERT_CHANNEL", "log").lower(),
        telegram_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", ""),
        alert_interval_minutes=_int("ALERT_INTERVAL_MINUTES", 5),
        alert_disk_percent=_int("ALERT_DISK_PERCENT", 85),
        alert_backup_max_age_hours=_int("ALERT_BACKUP_MAX_AGE_HOURS", 24),
        alert_slow_query_seconds=_int("ALERT_SLOW_QUERY_SECONDS", 300),
        alert_cooldown_minutes=_int("ALERT_COOLDOWN_MINUTES", 30),
        disk_path=os.getenv("DISK_PATH", ""),
    )
