import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


class ConfigError(Exception):
    """error"""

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

def _required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ConfigError(f"В файле .env не задана переменная {name}")
    return value


def get_settings() -> Settings:
    return Settings(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "5432")),
        dbname=_required("DB_NAME"),
        user=_required("DB_ADMIN_USER"),
        password=_required("DB_ADMIN_PASSWORD"),
        backup_dir=ROOT / os.getenv("BACKUP_DIR", "backups"),
        backup_keep=int(os.getenv("BACKUP_KEEP", "7")),
        pg_container=os.getenv("PG_CONTAINER", ""),
        backup_cron=os.getenv("BACKUP_CRON", "0 2 * * *"),
    )