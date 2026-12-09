import csv
import re
import secrets
import string
from pathlib import Path

import psycopg
from psycopg import sql

from .config import ROOT, get_settings
from .db import DbAdminError, connect

ROLE_PREFIX = "tpl_"
TEMPLATES = ("app", "analyst", "dba")
AUDIT_TABLE = "admin_audit_log"
SERVICE_TABLES = {AUDIT_TABLE, "schema_migrations"}
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,29}$")
PASSWORD_ALPHABET = string.ascii_letters + string.digits + "-_.!#"
USER_COMMANDS = ("user create", "user block", "user unblock", "user password", "user drop")


# ---------- Вспомогательные функции ----------

def validate_name(name: str) -> None:
    if not NAME_RE.match(name):
        raise DbAdminError(
            "Имя пользователя: 3-30 символов, строчные латинские буквы, цифры и _, "
            "начинается с буквы"
        )
    if name.startswith(ROLE_PREFIX):
        raise DbAdminError(f"Имена на «{ROLE_PREFIX}» зарезервированы под шаблоны ролей")


def generate_password(length: int = 16) -> str:
    length = max(length, 12)
    while True:
        password = "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(length))
        if (
            any(c.islower() for c in password)
            and any(c.isupper() for c in password)
            and any(c.isdigit() for c in password)
        ):
            return password


def save_credentials(name: str, password: str) -> Path:
    """Пароль в консоль не выводится: сохраняем в файл вне git (credentials/)."""
    s = get_settings()
    directory = ROOT / "credentials"
    directory.mkdir(exist_ok=True)
    path = directory / f"{name}.txt"
    path.write_text(
        f"user: {name}\npassword: {password}\n"
        f"host: {s.host}\nport: {s.port}\ndatabase: {s.dbname}\n",
        encoding="utf-8",
    )
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def _role_row(conn, name: str):
    return conn.execute(
        "SELECT rolsuper, rolcanlogin FROM pg_roles WHERE rolname = %s", (name,)
    ).fetchone()


def _tables(conn) -> list[str]:
    rows = conn.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name"
    ).fetchall()
    return [r[0] for r in rows]


def _require_user(conn, name: str):
    row = _role_row(conn, name)
    if row is None:
        raise DbAdminError(f"Пользователь «{name}» не найден")
    return row


def _check_not_protected(conn, name: str, action: str) -> None:
    """Требование 2.6: служебные учётные записи трогать нельзя."""
    row = _require_user(conn, name)
    current = conn.execute("SELECT current_user").fetchone()[0]
    protected = {"postgres", current, get_settings().user}
    if name in protected or row[0] or name.startswith(ROLE_PREFIX):
        raise DbAdminError(
            f"Операция «{action}» запрещена для «{name}»: это текущий пользователь, "
            "суперпользователь или шаблон роли"
        )


# ---------- Шаблоны ролей ----------
def ensure_template_roles() -> None:
    """Шаблоны ролей живут на уровне сервера и в копию одной базы не попадают.
    Без них pg_restore не сможет выполнить GRANT из копии."""
    with connect(dbname="postgres") as conn:
        for tpl in TEMPLATES:
            role_name = ROLE_PREFIX + tpl
            if _role_row(conn, role_name) is None:
                conn.execute(
                    sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role_name))
                )

def ensure_templates(conn) -> None:
    """Создаёт шаблоны ролей и выдаёт права. Безопасно вызывать повторно."""
    dbname = conn.info.dbname
    all_tables = _tables(conn)
    tables = [t for t in all_tables if t not in SERVICE_TABLES]
    has_audit = AUDIT_TABLE in all_tables
    table_list = sql.SQL(", ").join(sql.Identifier(t) for t in tables)

    privileges = {
        "analyst": "SELECT",
        "app": "SELECT, INSERT, UPDATE, DELETE",
        "dba": "ALL PRIVILEGES",
    }

    for tpl in TEMPLATES:
        role_name = ROLE_PREFIX + tpl
        role = sql.Identifier(role_name)
        if _role_row(conn, role_name) is None:
            conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
        conn.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(dbname), role)
        )
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
        if has_audit:
            conn.execute(
                sql.SQL("REVOKE ALL ON TABLE {} FROM {}").format(sql.Identifier(AUDIT_TABLE), role)
            )
        if tables:
            conn.execute(
                sql.SQL("GRANT {} ON TABLE {} TO {}").format(
                    sql.SQL(privileges[tpl]), table_list, role
                )
            )

    app_role = sql.Identifier(ROLE_PREFIX + "app")
    dba_role = sql.Identifier(ROLE_PREFIX + "dba")
    conn.execute(
        sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(app_role)
    )
    conn.execute(sql.SQL("GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO {}").format(dba_role))
    conn.execute(sql.SQL("GRANT ALL PRIVILEGES ON DATABASE {} TO {}").format(sql.Identifier(dbname), dba_role))
    conn.execute(sql.SQL("GRANT ALL ON SCHEMA public TO {}").format(dba_role))
    if has_audit:
        conn.execute(
            sql.SQL("GRANT SELECT ON TABLE {} TO {}").format(sql.Identifier(AUDIT_TABLE), dba_role)
        )


# ---------- Операции над пользователями ----------

def create_user(name: str, role: str) -> Path:
    validate_name(name)
    if role not in TEMPLATES:
        raise DbAdminError(f"Неизвестная роль «{role}». Доступны: {', '.join(TEMPLATES)}")
    password = generate_password()
    with connect() as conn:
        if _role_row(conn, name) is not None:
            raise DbAdminError(f"Пользователь «{name}» уже существует")
        ensure_templates(conn)
        conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(name), sql.Literal(password)
            )
        )
        conn.execute(
            sql.SQL("GRANT {} TO {}").format(
                sql.Identifier(ROLE_PREFIX + role), sql.Identifier(name)
            )
        )
    return save_credentials(name, password)


def set_login(name: str, enabled: bool) -> None:
    with connect() as conn:
        if enabled:
            _require_user(conn, name)
            if name.startswith(ROLE_PREFIX):
                raise DbAdminError("Шаблоны ролей не должны получать право входа")
        else:
            _check_not_protected(conn, name, "блокировка")
        conn.execute(
            sql.SQL("ALTER ROLE {} {}").format(
                sql.Identifier(name), sql.SQL("LOGIN" if enabled else "NOLOGIN")
            )
        )


def change_password(name: str) -> Path:
    password = generate_password()
    with connect() as conn:
        _check_not_protected(conn, name, "смена пароля")
        conn.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(name), sql.Literal(password)
            )
        )
    return save_credentials(name, password)


def drop_user(name: str) -> None:
    try:
        with connect() as conn:
            _check_not_protected(conn, name, "удаление")
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))
    except psycopg.Error as e:
        raise DbAdminError(f"Не удалось удалить пользователя «{name}»: {e}") from e


# ---------- Список и реестр доступов ----------

def _fetch_users(conn):
    return conn.execute(
        "SELECT r.rolname, r.rolcanlogin, r.rolsuper, "
        "coalesce((SELECT string_agg(g.rolname, ', ' ORDER BY g.rolname) "
        "          FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid "
        "          WHERE m.member = r.oid), '') "
        "FROM pg_roles r "
        "WHERE r.rolname NOT LIKE %s AND r.rolname NOT LIKE %s "
        "ORDER BY r.rolname",
        ("pg\\_%", ROLE_PREFIX.replace("_", "\\_") + "%"),
    ).fetchall()


def list_users() -> list[tuple]:
    with connect() as conn:
        return _fetch_users(conn)


def _object_privileges(conn, name: str) -> str:
    rows = conn.execute(
        "SELECT c.relname, "
        "has_table_privilege(%s::name, c.oid, 'SELECT'), "
        "has_table_privilege(%s::name, c.oid, 'INSERT'), "
        "has_table_privilege(%s::name, c.oid, 'UPDATE'), "
        "has_table_privilege(%s::name, c.oid, 'DELETE') "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY c.relname",
        (name, name, name, name),
    ).fetchall()
    parts = []
    for table, *flags in rows:
        granted = [
            p for p, ok in zip(("SELECT", "INSERT", "UPDATE", "DELETE"), flags, strict=True) if ok
        ]
        if granted:
            parts.append(f"{table}:{'+'.join(granted)}")
    return "; ".join(parts) if parts else "-"


def _last_change(conn, name: str, has_audit: bool) -> str:
    if not has_audit:
        return ""
    row = conn.execute(
        "SELECT max(ts) FROM admin_audit_log "
        "WHERE command = ANY(%s) AND params->>'name' = %s AND result = 'success'",
        (list(USER_COMMANDS), name),
    ).fetchone()
    return f"{row[0]:%Y-%m-%d %H:%M:%S}" if row and row[0] else ""


def export_registry(output: Path) -> int:
    """Выгружает реестр доступов в CSV. Возвращает число строк."""
    with connect() as conn:
        has_audit = AUDIT_TABLE in _tables(conn)
        records = []
        for name, can_login, is_super, roles in _fetch_users(conn):
            privileges = "ALL (суперпользователь)" if is_super else _object_privileges(conn, name)
            records.append([
                name,
                "LOGIN" if can_login else "NOLOGIN",
                "да" if is_super else "нет",
                roles or "-",
                privileges,
                _last_change(conn, name, has_audit),
            ])

    output.parent.mkdir(parents=True, exist_ok=True)
    with open(output, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["user", "login", "superuser", "roles", "privileges", "last_change"])
        writer.writerows(records)
    return len(records)
