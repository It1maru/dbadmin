import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

from psycopg import sql

from .config import Settings, get_settings
from .db import DbAdminError, connect
from .users import ensure_template_roles

NAME_RE = re.compile(r"^(?P<db>.+)_(?P<ts>\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.dump$")


def human_size(n: float) -> str:
    for unit in ("Б", "КБ", "МБ"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "Б" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} ГБ"


def _pg_command(s: Settings, tool: str, *args: str) -> tuple[list[str], dict]:
    """Собирает команду pg_dump/pg_restore: внутри контейнера или напрямую."""
    env = os.environ.copy()
    env["PGPASSWORD"] = s.password
    if s.pg_container:
        cmd = ["docker", "exec", "-i", "-e", "PGPASSWORD", s.pg_container,
               tool, "-U", s.user, *args]
    else:
        cmd = [tool, "-h", s.host, "-p", str(s.port), "-U", s.user, *args]
    return cmd, env


def list_backups(dbname: str | None = None) -> list[Path]:
    """Копии от новых к старым (опционально только для одной БД)."""
    s = get_settings()
    if not s.backup_dir.exists():
        return []
    found = []
    for p in s.backup_dir.iterdir():
        m = NAME_RE.match(p.name)
        if m and (dbname is None or m["db"] == dbname):
            found.append((m["ts"], p))
    found.sort(key=lambda item: item[0], reverse=True)
    return [p for _, p in found]


def rotate(dbname: str) -> list[Path]:
    """Оставляет N последних копий базы, остальные удаляет."""
    keep = max(1, get_settings().backup_keep)
    removed = []
    for p in list_backups(dbname)[keep:]:
        p.unlink()
        removed.append(p)
    return removed


def create_backup(dbname: str | None = None) -> tuple[Path, list[Path]]:
    """Создаёт сжатую копию (pg_dump -Fc). Возвращает (файл, удалённые старые)."""
    s = get_settings()
    dbname = dbname or s.dbname
    s.backup_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    path = s.backup_dir / f"{dbname}_{stamp}.dump"
    cmd, env = _pg_command(s, "pg_dump", "-Fc", dbname)

    try:
        with open(path, "wb") as f:
            proc = subprocess.run(cmd, env=env, stdout=f, stderr=subprocess.PIPE)
    except FileNotFoundError as e:
        path.unlink(missing_ok=True)
        raise DbAdminError(
            f"Не найдена программа {cmd[0]}. Проверьте PG_CONTAINER в .env и что Docker запущен"
        ) from e

    if proc.returncode != 0:
        path.unlink(missing_ok=True)
        details = proc.stderr.decode(errors="replace").strip()
        raise DbAdminError(f"pg_dump завершился с ошибкой: {details}")

    return path, rotate(dbname)


# ---------- Восстановление и проверка ----------

def resolve_backup(file: str | None, dbname: str | None = None) -> Path:
    """Находит файл копии: без аргумента берёт последнюю копию базы."""
    s = get_settings()
    if file is None:
        items = list_backups(dbname or s.dbname)
        if not items:
            raise DbAdminError("Копий нет. Сначала выполните: backup create")
        return items[0]
    path = Path(file)
    if not path.exists():
        path = s.backup_dir / file
    if not path.exists():
        raise DbAdminError(f"Файл копии не найден: {file}")
    return path


def database_exists(name: str) -> bool:
    with connect(dbname="postgres") as conn:
        row = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
    return row is not None


def create_database(name: str) -> None:
    # CREATE DATABASE нельзя выполнять внутри транзакции -> autocommit
    with connect(autocommit=True, dbname="postgres") as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


def drop_database(name: str) -> None:
    with connect(autocommit=True, dbname="postgres") as conn:
        conn.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        )


def restore_backup(path: Path, target: str) -> float:
    """Восстанавливает копию в базу target (создаёт её, если нет). Возвращает секунды."""
    s = get_settings()
    started = time.monotonic()
    ensure_template_roles()  # роли сервера в копию не входят
    if not database_exists(target):
        create_database(target)
    if not database_exists(target):
        create_database(target)

    cmd, env = _pg_command(
        s, "pg_restore", "--clean", "--if-exists", "--no-owner", "-d", target
    )
    try:
        with open(path, "rb") as f:
            proc = subprocess.run(
                cmd, env=env, stdin=f, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
    except FileNotFoundError as e:
        raise DbAdminError(
            f"Не найдена программа {cmd[0]}. Проверьте PG_CONTAINER в .env и что Docker запущен"
        ) from e

    if proc.returncode != 0:
        details = proc.stderr.decode(errors="replace").strip()
        raise DbAdminError(f"pg_restore завершился с ошибкой: {details}")
    return time.monotonic() - started


def list_tables(conn) -> list[str]:
    rows = conn.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name"
    ).fetchall()
    return [r[0] for r in rows]


def count_rows(conn, table: str) -> int:
    query = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
    return conn.execute(query).fetchone()[0]

VERIFY_SKIP = {"admin_audit_log"}

def verify_backup(path: Path, source_db: str) -> list[tuple[str, int, int | None]]:
    """Восстанавливает копию во временную БД и сравнивает число строк с исходной.

    Возвращает список (таблица, строк в базе, строк в копии или None)."""
    temp = f"verify_{datetime.now():%Y%m%d_%H%M%S}"
    try:
        restore_backup(path, temp)
        with connect(dbname=source_db) as src, connect(dbname=temp) as tmp:
            tmp_tables = set(list_tables(tmp))
            result = []
            for table in list_tables(src):
                if table in VERIFY_SKIP:
                    continue
                in_db = count_rows(src, table)
                in_copy = count_rows(tmp, table) if table in tmp_tables else None
                result.append((table, in_db, in_copy))
        return result
    finally:
        drop_database(temp) 