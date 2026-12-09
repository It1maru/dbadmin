import functools
import getpass
import inspect
import json
import logging
from logging.handlers import RotatingFileHandler

import typer

from .config import ROOT, ConfigError
from .db import DbAdminError, connect

LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)

logger = logging.getLogger("dbadmin")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    _handler = RotatingFileHandler(
        LOG_DIR / "dbadmin.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8"
    )
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(_handler)

DDL = """
CREATE TABLE IF NOT EXISTS admin_audit_log (
    id          BIGSERIAL PRIMARY KEY,
    ts          TIMESTAMPTZ NOT NULL DEFAULT now(),
    admin_name  TEXT NOT NULL,
    command     TEXT NOT NULL,
    params      JSONB NOT NULL DEFAULT '{}',
    result      TEXT NOT NULL CHECK (result IN ('success', 'error')),
    error_text  TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON admin_audit_log (ts);
CREATE INDEX IF NOT EXISTS idx_audit_admin ON admin_audit_log (admin_name);
CREATE INDEX IF NOT EXISTS idx_audit_command ON admin_audit_log (command);
REVOKE UPDATE, DELETE, TRUNCATE ON admin_audit_log FROM PUBLIC;
"""
_table_ready = False

SENSITIVE_WORDS = ("password", "passwd", "token", "secret")


def _ensure_table(conn) -> None:
    global _table_ready
    if not _table_ready:
        conn.execute(DDL)
        _table_ready = True


def mask_params(params: dict) -> dict:
    return {
        key: "***" if any(w in key.lower() for w in SENSITIVE_WORDS) else value
        for key, value in params.items()
    }


def write_audit(command: str, params: dict, result: str, error_text: str | None = None) -> None:
    admin = getpass.getuser()
    safe_params = json.dumps(mask_params(params), ensure_ascii=False, default=str)
    logger.info(
        "command=%s admin=%s result=%s params=%s error=%s",
        command, admin, result, safe_params, error_text,
    )
    try:
        with connect() as conn:
            _ensure_table(conn)
            conn.execute(
                "INSERT INTO admin_audit_log (admin_name, command, params, result, error_text) "
                "VALUES (%s, %s, %s::jsonb, %s, %s)",
                (admin, command, safe_params, result, error_text),
            )
    except Exception as e:  # журнал не должен ронять саму команду
        logger.error("Не удалось записать в admin_audit_log: %s", e)


def audited(command_name: str, log: bool = True):

    def decorator(func):
        signature = inspect.signature(func)

        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            params = dict(signature.bind_partial(*args, **kwargs).arguments)

            def record(result: str, error_text: str | None = None) -> None:
                if log:
                    write_audit(command_name, params, result, error_text)

            try:
                value = func(*args, **kwargs)
            except (DbAdminError, ConfigError) as e:
                record("error", str(e))
                typer.secho(f"Ошибка: {e}", fg=typer.colors.RED, err=True)
                raise typer.Exit(code=1) from e
            except typer.Exit as e:
                ok = e.exit_code == 0
                record("success" if ok else "error", None if ok else f"exit code {e.exit_code}")
                raise
            except typer.Abort:
                record("error", "Отменено пользователем")
                typer.echo("Отменено.")
                raise typer.Exit(code=1) from None
            except Exception as e:
                logger.exception("Необработанная ошибка в команде %s", command_name)
                record("error", f"{type(e).__name__}: {e}")
                typer.secho(f"Внутренняя ошибка: {e}", fg=typer.colors.RED, err=True)
                raise typer.Exit(code=2) from e
            record("success")
            return value

        return wrapper

    return decorator


def fetch_log(admin=None, command=None, since=None, until=None, limit=20):
    where, values = [], []
    if admin:
        where.append("admin_name = %s")
        values.append(admin)
    if command:
        where.append("command = %s")
        values.append(command)
    if since:
        where.append("ts >= %s")
        values.append(since)
    if until:
        where.append("ts < %s + interval '1 day'")
        values.append(until)

    sql = "SELECT ts, admin_name, command, result, params, error_text FROM admin_audit_log"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY ts DESC, id DESC LIMIT %s"
    values.append(limit)

    with connect() as conn:
        _ensure_table(conn)
        return conn.execute(sql, values).fetchall()
