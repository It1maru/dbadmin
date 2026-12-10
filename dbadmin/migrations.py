import getpass
import re
from dataclasses import dataclass
from pathlib import Path

import psycopg

from .audit import logger
from .config import ROOT
from .db import DbAdminError, connect

MIGRATIONS_DIR = ROOT / "migrations"
FILE_RE = re.compile(r"^(?P<version>\d{3})_(?P<name>[a-z0-9_]+)\.sql$")
NAME_RE = re.compile(r"^[a-z0-9_]+$")
UP_MARK = "-- migrate:up"
DOWN_MARK = "-- migrate:down"

TABLE_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    applied_by  TEXT NOT NULL
)
"""

TEMPLATE = f"""-- Опишите изменение схемы в разделе up, а способ его отменить в разделе down.
-- Оба раздела должны содержать SQL: пустые разделы утилита не принимает.

{UP_MARK}
-- ... SQL изменения

{DOWN_MARK}
-- ... SQL отката
"""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up: str
    down: str

    @property
    def label(self) -> str:
        return f"{self.version:03d}_{self.name}"


def _has_sql(text: str) -> bool:
    """Есть ли в разделе хоть одна строка, не являющаяся пустой или комментарием."""
    return any(line.strip() and not line.strip().startswith("--") for line in text.splitlines())


def _short(error: Exception) -> str:
    lines = str(error).strip().splitlines()
    return lines[0] if lines else type(error).__name__


# Чтение файлов

def parse_migration(path: Path) -> Migration:
    match = FILE_RE.match(path.name)
    if not match:
        raise DbAdminError(f"Неверное имя файла миграции «{path.name}» (нужно вида 001_name.sql)")
    text = path.read_text(encoding="utf-8")
    up_pos, down_pos = text.find(UP_MARK), text.find(DOWN_MARK)
    if up_pos == -1 or down_pos == -1 or down_pos < up_pos:
        raise DbAdminError(
            f"{path.name}: нужны разделы «{UP_MARK}» и «{DOWN_MARK}» (именно в таком порядке)"
        )
    up = text[up_pos + len(UP_MARK):down_pos].strip()
    down = text[down_pos + len(DOWN_MARK):].strip()
    if not _has_sql(up):
        raise DbAdminError(f"{path.name}: раздел up пустой")
    if not _has_sql(down):
        raise DbAdminError(f"{path.name}: раздел down пустой")
    return Migration(int(match["version"]), match["name"], up, down)


def load_migrations(directory: Path | None = None) -> list[Migration]:
    directory = directory or MIGRATIONS_DIR
    if not directory.exists():
        return []
    migrations = [parse_migration(p) for p in sorted(directory.glob("*.sql"))]
    versions = [m.version for m in migrations]
    if len(versions) != len(set(versions)):
        raise DbAdminError("В каталоге migrations/ есть файлы с одинаковым номером")
    return sorted(migrations, key=lambda m: m.version)


def new_migration(name: str, directory: Path | None = None) -> Path:
    """Создаёт пустой шаблон со следующим по порядку номером."""
    directory = directory or MIGRATIONS_DIR
    if not NAME_RE.match(name):
        raise DbAdminError("Название миграции: строчные латинские буквы, цифры и _")
    directory.mkdir(parents=True, exist_ok=True)
    versions = [int(m["version"]) for p in directory.glob("*.sql") if (m := FILE_RE.match(p.name))]
    path = directory / f"{max(versions, default=0) + 1:03d}_{name}.sql"
    if path.exists():
        raise DbAdminError(f"Файл уже существует: {path.name}")
    path.write_text(TEMPLATE, encoding="utf-8")
    return path


# Таблица schema_migrations

def _ensure_table(conn) -> None:
    conn.execute(TABLE_DDL)


def _applied(conn) -> dict[int, tuple]:
    rows = conn.execute(
        "SELECT version, name, applied_at, applied_by FROM schema_migrations ORDER BY version"
    ).fetchall()
    return {row[0]: row for row in rows}


# Применение и откат

def migrate_up(report=None, directory: Path | None = None) -> list[Migration]:
    """Применяет все ожидающие миграции по порядку, каждую в своей транзакции."""
    migrations = load_migrations(directory)
    with connect() as conn:
        _ensure_table(conn)
        done = set(_applied(conn))

    applied = []
    for migration in (m for m in migrations if m.version not in done):
        try:
            with connect() as conn:  # выход из with с ошибкой = откат транзакции
                conn.execute(migration.up)
                conn.execute(
                    "INSERT INTO schema_migrations (version, name, applied_by) VALUES (%s, %s, %s)",
                    (migration.version, migration.name, getpass.getuser()),
                )
        except psycopg.Error as e:
            raise DbAdminError(
                f"Миграция {migration.label} не применена, изменения откатены: {_short(e)}"
            ) from e
        logger.info("Применена миграция %s", migration.label)
        applied.append(migration)
        if report:
            report(migration)
    return applied


def plan_down(steps: int = 1, directory: Path | None = None) -> list[Migration]:
    """Какие миграции будут откачены (последние применённые, от новых к старым)."""
    by_version = {m.version: m for m in load_migrations(directory)}
    with connect() as conn:
        _ensure_table(conn)
        versions = sorted(_applied(conn), reverse=True)[:steps]

    plan = []
    for version in versions:
        if version not in by_version:
            raise DbAdminError(f"Нет файла миграции №{version:03d}: откат невозможен")
        plan.append(by_version[version])
    return plan


def run_down(plan: list[Migration], report=None) -> None:
    for migration in plan:
        try:
            with connect() as conn:
                conn.execute(migration.down)
                conn.execute("DELETE FROM schema_migrations WHERE version = %s", (migration.version,))
        except psycopg.Error as e:
            raise DbAdminError(
                f"Откат {migration.label} не выполнен, изменения отменены: {_short(e)}"
            ) from e
        logger.info("Откачена миграция %s", migration.label)
        if report:
            report(migration)

def migration_status(directory: Path | None = None) -> list[tuple[str, str, str, str, str]]:
    """Строки (номер, название, состояние, дата применения, автор)."""
    files = {m.version: m for m in load_migrations(directory)}
    with connect() as conn:
        _ensure_table(conn)
        applied = _applied(conn)

    rows = []
    for version in sorted(set(files) | set(applied)):
        if version in applied:
            _, name, applied_at, author = applied[version]
            state = "применена" if version in files else "нет файла"
            rows.append((f"{version:03d}", name, state, f"{applied_at.astimezone():%Y-%m-%d %H:%M:%S}", author))
        else:
            rows.append((f"{version:03d}", files[version].name, "ожидает", "-", "-"))
    return rows
