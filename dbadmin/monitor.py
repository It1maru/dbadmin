import re
import shutil
import subprocess
from datetime import datetime

from .audit import logger
from .backup import list_backups
from .config import ROOT, get_settings
from .db import DbAdminError, connect

DEFAULT_SLOW_SECONDS = 30
PG_DATA_DIR = "/var/lib/postgresql/data"

DURATION_SQL = (
    "extract(epoch from now() - "
    "CASE WHEN state = 'active' THEN query_start ELSE state_change END)"
)
SESSION_FILTER = (
    "backend_type = 'client backend' AND datname = current_database() "
    "AND pid <> pg_backend_pid()"
)
PASSWORD_RE = re.compile(r"(password\s+)'[^']*'", re.IGNORECASE)


# ---------- Форматирование ----------

def clean_query(text: str | None, limit: int = 60) -> str:
    """Одна строка, пароли замаскированы, длинный текст обрезан."""
    text = " ".join((text or "").split())
    text = PASSWORD_RE.sub(r"\1'***'", text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def human_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} с"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} мин {sec} с"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} ч {minutes} мин"
    return f"{hours // 24} дн"


# ---------- Сессии, долгие запросы, блокировки ----------

def fetch_sessions(conn, min_seconds: float | None = None, active_only: bool = False) -> list[tuple]:
    """Сессии текущей БД: (pid, user, ip, state, секунды, запрос)."""
    where = [SESSION_FILTER]
    values: list = []
    if active_only:
        where.append("state <> 'idle'")
    if min_seconds is not None:
        where.append("state IN ('active', 'idle in transaction')")
        where.append(DURATION_SQL + " > %s")
        values.append(min_seconds)
    query = (
        "SELECT pid, usename, coalesce(client_addr::text, 'local'), state, "
        + DURATION_SQL
        + ", query FROM pg_stat_activity WHERE "
        + " AND ".join(where)
        + " ORDER BY "
        + DURATION_SQL
        + " DESC"
    )
    rows = conn.execute(query, values).fetchall()
    return [(pid, user, ip, state, float(secs or 0), q) for pid, user, ip, state, secs, q in rows]


def session_counts(conn, slow_seconds: float) -> tuple[int, int, int, int]:
    """(всего, активных, заблокированных, долгих) сессий текущей БД."""
    query = (
        "SELECT count(*), "
        + "count(*) FILTER (WHERE state = 'active'), "
        + "count(*) FILTER (WHERE cardinality(pg_blocking_pids(pid)) > 0), "
        + "count(*) FILTER (WHERE state IN ('active', 'idle in transaction') AND "
        + DURATION_SQL
        + " > %s) FROM pg_stat_activity WHERE "
        + SESSION_FILTER
    )
    return tuple(conn.execute(query, (slow_seconds,)).fetchone())


def fetch_locks(conn) -> list[tuple]:
    """Пары «кого блокируют»: (pid, user, таблица, запрос, pid блокирующего, user, state, запрос)."""
    return conn.execute(
        "SELECT a.pid, a.usename, "
        "coalesce((SELECT l.relation::regclass::text FROM pg_locks l "
        "          WHERE l.pid = a.pid AND NOT l.granted AND l.locktype = 'relation' "
        "          LIMIT 1), '-'), "
        "a.query, b.pid, b.usename, b.state, b.query "
        "FROM pg_stat_activity a "
        "CROSS JOIN LATERAL unnest(pg_blocking_pids(a.pid)) AS bp(blocking_pid) "
        "JOIN pg_stat_activity b ON b.pid = bp.blocking_pid "
        "WHERE a.datname = current_database() ORDER BY a.pid"
    ).fetchall()


def find_session(pid: int) -> tuple:
    """(pid, user, state, query) или ошибка, если такой сессии нет."""
    with connect() as conn:
        row = conn.execute(
            "SELECT pid, usename, state, query FROM pg_stat_activity "
            "WHERE pid = %s AND backend_type = 'client backend' "
            "AND datname = current_database()",
            (pid,),
        ).fetchone()
    if row is None:
        raise DbAdminError(f"Сессия с PID {pid} не найдена (список: session list)")
    return row


def terminate_session(pid: int) -> None:
    info = find_session(pid)
    with connect() as conn:
        done = conn.execute("SELECT pg_terminate_backend(%s)", (pid,)).fetchone()[0]
    if not done:
        raise DbAdminError(f"Не удалось завершить сессию {pid}")
    logger.info("Завершена сессия pid=%s пользователь=%s состояние=%s", pid, info[1], info[2])


# ---------- Размеры ----------

def database_sizes(conn) -> list[tuple[str, int]]:
    return conn.execute(
        "SELECT datname, pg_database_size(datname) FROM pg_database "
        "WHERE NOT datistemplate ORDER BY 2 DESC"
    ).fetchall()


def top_tables(conn, limit: int = 10) -> list[tuple[str, int, int]]:
    """(таблица, полный размер с индексами, оценка числа строк)."""
    return conn.execute(
        "SELECT schemaname || '.' || relname, pg_total_relation_size(relid), n_live_tup "
        "FROM pg_stat_user_tables ORDER BY 2 DESC LIMIT %s",
        (limit,),
    ).fetchall()


# ---------- Диск ----------

def parse_df(output: str) -> tuple[int, int, int, float]:
    """Разбирает вывод `df -Pk`: (всего, занято, свободно) в байтах и процент занятого."""
    lines = output.strip().splitlines()
    if len(lines) < 2:
        raise DbAdminError("Не удалось разобрать вывод df")
    parts = lines[-1].split()
    try:
        total, used, free = (int(x) * 1024 for x in parts[1:4])
    except (ValueError, IndexError) as e:
        raise DbAdminError("Не удалось разобрать вывод df") from e
    percent = used / (used + free) * 100 if (used + free) else 0.0
    return total, used, free, percent


def disk_usage() -> tuple[int, int, int, float]:
    """Диск сервера БД: внутри контейнера, а без PG_CONTAINER диск этого компьютера."""
    s = get_settings()
    if s.pg_container:
        cmd = ["docker", "exec", s.pg_container, "df", "-Pk", PG_DATA_DIR]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        except (FileNotFoundError, subprocess.TimeoutExpired) as e:
            raise DbAdminError("Не удалось запустить df (проверьте, что Docker запущен)") from e
        if proc.returncode != 0:
            raise DbAdminError(f"df завершился с ошибкой: {proc.stderr.strip()}")
        return parse_df(proc.stdout)

    usage = shutil.disk_usage(s.disk_path or ROOT)
    percent = usage.used / usage.total * 100 if usage.total else 0.0
    return usage.total, usage.used, usage.free, percent


# ---------- Последняя резервная копия ----------

def last_backup_info() -> tuple[str, float] | None:
    """(имя файла, возраст в секундах) или None, если копий нет."""
    items = list_backups(get_settings().dbname)
    if not items:
        return None
    path = items[0]
    return path.name, datetime.now().timestamp() - path.stat().st_mtime
