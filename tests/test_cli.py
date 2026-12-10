from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from helpers import FakeConn
from typer.testing import CliRunner

from dbadmin import audit, cli
from dbadmin.db import DbAdminError

runner = CliRunner()


@pytest.fixture(autouse=True)
def no_journal(monkeypatch):
    """Команды в этих тестах не пишут в настоящий журнал."""
    monkeypatch.setattr(audit, "write_audit", lambda *args, **kwargs: None)


def run(*args, **kwargs):
    return runner.invoke(cli.app, list(args), **kwargs)


@pytest.mark.parametrize(
    "group",
    [None, "audit", "backup", "user", "session", "db", "alert", "migrate", "scheduler"],
)
def test_help_pages(group):
    args = ["--help"] if group is None else [group, "--help"]
    assert run(*args).exit_code == 0


# ---------- status ----------

STATUS_ANSWERS = [
    ("select version()", [("PostgreSQL 16.4",)]),
    ("pg_size_pretty", [("technosklad", "12 MB")]),
    ("information_schema", [(4,)]),
]


def test_status_shows_summary(monkeypatch):
    conn = FakeConn(answers=STATUS_ANSWERS)
    monkeypatch.setattr(cli, "connect", lambda *args, **kwargs: conn)
    monkeypatch.setattr(cli, "session_counts", lambda conn, seconds: (5, 2, 1, 0))
    monkeypatch.setattr(
        cli, "disk_usage", lambda: (1000 * 1024, 400 * 1024, 600 * 1024, 40.0)
    )
    monkeypatch.setattr(cli, "last_backup_info", lambda: ("technosklad_x.dump", 7200))

    result = run("status")

    assert result.exit_code == 0
    assert "PostgreSQL 16.4" in result.output
    assert "12 MB" in result.output
    assert "заблокированных 1" in result.output
    assert "technosklad_x.dump" in result.output


def test_status_survives_disk_error(monkeypatch):
    conn = FakeConn(answers=STATUS_ANSWERS)

    def broken_disk():
        raise DbAdminError("нет docker")

    monkeypatch.setattr(cli, "connect", lambda *args, **kwargs: conn)
    monkeypatch.setattr(cli, "session_counts", lambda conn, seconds: (0, 0, 0, 0))
    monkeypatch.setattr(cli, "disk_usage", broken_disk)
    monkeypatch.setattr(cli, "last_backup_info", lambda: None)

    result = run("status")

    assert result.exit_code == 0
    assert "недоступно" in result.output
    assert "копий нет" in result.output


# ---------- audit ----------

def test_audit_show_empty_and_rows(monkeypatch):
    monkeypatch.setattr(cli, "fetch_log", lambda *args: [])
    assert "Записей нет" in run("audit", "show").output

    row = (datetime(2026, 12, 9, 12, 0, 0), "axiva", "status", "success", {}, None)
    monkeypatch.setattr(cli, "fetch_log", lambda *args: [row])
    result = run("audit", "show", "--since", "2026-12-01")
    assert result.exit_code == 0
    assert "axiva" in result.output
    assert "success" in result.output


# ---------- backup ----------

def test_backup_list_empty_and_files(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "list_backups", lambda db=None: [])
    assert "Копий нет" in run("backup", "list").output

    dump = tmp_path / "technosklad_2026-12-01_10-00-00.dump"
    dump.write_bytes(b"x" * 2048)
    monkeypatch.setattr(cli, "list_backups", lambda db=None: [dump])
    result = run("backup", "list")
    assert dump.name in result.output
    assert "2.0 КБ" in result.output


def test_backup_create_reports_file_and_rotation(tmp_path, monkeypatch):
    dump = tmp_path / "technosklad_2026-12-01_10-00-00.dump"
    dump.write_bytes(b"x" * 2048)
    monkeypatch.setattr(cli, "create_backup", lambda db=None: (dump, [tmp_path / "old"]))

    result = run("backup", "create")

    assert result.exit_code == 0
    assert dump.name in result.output
    assert "ротация" in result.output


def test_backup_create_error_gives_exit_code_1(monkeypatch):
    def failing(db=None):
        raise DbAdminError("pg_dump завершился с ошибкой")

    monkeypatch.setattr(cli, "create_backup", failing)

    result = run("backup", "create")

    assert result.exit_code == 1
    assert "pg_dump завершился с ошибкой" in result.output


def stub_restore(monkeypatch, database_exists):
    calls = []
    monkeypatch.setattr(
        cli, "resolve_backup", lambda file, db: Path("technosklad_2026-12-01_10-00-00.dump")
    )
    monkeypatch.setattr(cli, "database_exists", lambda name: database_exists)
    monkeypatch.setattr(cli, "restore_backup", lambda path, target: calls.append(target) or 1.5)
    return calls


def test_restore_asks_confirmation_and_can_be_cancelled(monkeypatch):
    calls = stub_restore(monkeypatch, database_exists=True)

    result = run("backup", "restore", input="n\n")

    assert result.exit_code == 1
    assert "Отменено" in result.output
    assert calls == []


def test_restore_with_yes_skips_question(monkeypatch):
    calls = stub_restore(monkeypatch, database_exists=True)

    result = run("backup", "restore", "--yes")

    assert result.exit_code == 0
    assert calls == ["technosklad"]
    assert "1.5 с" in result.output


def test_restore_into_new_database_does_not_ask(monkeypatch):
    calls = stub_restore(monkeypatch, database_exists=False)

    result = run("backup", "restore", "--target", "technosklad_restore")

    assert result.exit_code == 0
    assert calls == ["technosklad_restore"]


def test_backup_verify_results(monkeypatch):
    monkeypatch.setattr(cli, "resolve_backup", lambda file, db: Path("x.dump"))

    monkeypatch.setattr(cli, "verify_backup", lambda path, source: [("clients", 2, 2)])
    good = run("backup", "verify")
    assert good.exit_code == 0
    assert "Копия корректна" in good.output

    monkeypatch.setattr(
        cli, "verify_backup", lambda path, source: [("clients", 2, 2), ("orders", 2, 1)]
    )
    bad = run("backup", "verify")
    assert bad.exit_code == 1
    assert "РАСХОЖДЕНИЕ" in bad.output


# ---------- scheduler ----------

def test_scheduler_start_stops_on_ctrl_c(monkeypatch):
    def interrupt():
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "build_scheduler", lambda: SimpleNamespace(start=interrupt))

    result = run("scheduler", "start")

    assert result.exit_code == 0
    assert "Планировщик остановлен" in result.output


# ---------- users ----------

def test_user_create_does_not_print_password(monkeypatch):
    monkeypatch.setattr(cli, "create_user", lambda name, role: Path("credentials/ivanov.txt"))

    result = run("user", "create", "ivanov", "--role", "analyst")

    assert result.exit_code == 0
    assert "credentials" in result.output
    assert "В консоль пароль не выводится" in result.output


def test_user_block_unblock_password(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "set_login", lambda name, enabled: calls.append((name, enabled)))
    monkeypatch.setattr(cli, "change_password", lambda name: Path("credentials/ivanov.txt"))

    assert run("user", "block", "ivanov").exit_code == 0
    assert run("user", "unblock", "ivanov").exit_code == 0
    assert run("user", "password", "ivanov").exit_code == 0
    assert calls == [("ivanov", False), ("ivanov", True)]


def test_user_drop_requires_confirmation(monkeypatch):
    dropped = []
    monkeypatch.setattr(cli, "drop_user", dropped.append)

    cancelled = run("user", "drop", "ivanov", input="n\n")
    assert cancelled.exit_code == 1
    assert dropped == []

    assert run("user", "drop", "ivanov", "--yes").exit_code == 0
    assert dropped == ["ivanov"]


def test_user_list_and_export(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cli, "list_users",
        lambda: [
            ("ivanov", True, False, "tpl_analyst"),
            ("app_user", False, False, "tpl_app"),
            ("postgres", True, True, ""),
        ],
    )
    result = run("user", "list")
    assert "NOLOGIN" in result.output
    assert "суперпользователь" in result.output

    monkeypatch.setattr(cli, "export_registry", lambda output: 2)
    exported = run("user", "export", "--output", str(tmp_path / "registry.csv"))
    assert exported.exit_code == 0
    assert "2 польз." in exported.output


# ---------- sessions and monitoring ----------

SESSIONS = [(101, "ivanov", "local", "active", 75.0, "SELECT pg_sleep(600)")]


def use_fake_connection(monkeypatch):
    monkeypatch.setattr(cli, "connect", lambda *args, **kwargs: FakeConn())


def test_session_list_and_slow(monkeypatch):
    use_fake_connection(monkeypatch)
    monkeypatch.setattr(
        cli, "fetch_sessions", lambda conn, min_seconds=None, active_only=False: SESSIONS
    )
    listed = run("session", "list")
    assert "101" in listed.output
    assert "1 мин 15 с" in listed.output

    monkeypatch.setattr(
        cli, "fetch_sessions", lambda conn, min_seconds=None, active_only=False: []
    )
    assert "Запросов дольше 30 с нет" in run("session", "slow").output


def test_session_locks(monkeypatch):
    use_fake_connection(monkeypatch)
    monkeypatch.setattr(cli, "fetch_locks", lambda conn: [])
    assert "Блокировок нет" in run("session", "locks").output

    monkeypatch.setattr(
        cli, "fetch_locks",
        lambda conn: [
            (101, "ivanov", "products", "SELECT 1", 100, "dbadmin", "active", "SELECT pg_sleep(600)")
        ],
    )
    result = run("session", "locks")
    assert "ждёт таблицу products" in result.output
    assert "блокирует PID 100" in result.output


def test_session_kill_confirmation(monkeypatch):
    killed = []
    monkeypatch.setattr(
        cli, "find_session", lambda pid: (pid, "ivanov", "active", "SELECT pg_sleep(600)")
    )
    monkeypatch.setattr(cli, "terminate_session", killed.append)

    cancelled = run("session", "kill", "101", input="n\n")
    assert cancelled.exit_code == 1
    assert killed == []

    done = run("session", "kill", "101", "--yes")
    assert done.exit_code == 0
    assert killed == [101]


def test_db_size_and_disk(monkeypatch):
    use_fake_connection(monkeypatch)
    monkeypatch.setattr(cli, "database_sizes", lambda conn: [("technosklad", 12 * 1024 * 1024)])
    monkeypatch.setattr(cli, "top_tables", lambda conn, limit: [("public.orders", 8192, 2)])
    size = run("db", "size")
    assert "12.0 МБ" in size.output
    assert "public.orders" in size.output

    monkeypatch.setattr(cli, "disk_usage", lambda: (1000 * 1024, 400 * 1024, 600 * 1024, 40.0))
    disk = run("db", "disk")
    assert "40%" in disk.output
    assert "Свободно" in disk.output


# ---------- alerts ----------

def test_alert_check(monkeypatch):
    monkeypatch.setattr(cli, "run_checks", lambda: ({}, []))
    assert "Проблем не найдено" in run("alert", "check").output

    monkeypatch.setattr(cli, "run_checks", lambda: ({"disk": "Диск заполнен"}, ["Диск заполнен"]))
    result = run("alert", "check")
    assert "Проблема: Диск заполнен" in result.output
    assert "Отправлено оповещений: 1" in result.output


def test_alert_test_and_chat_id(monkeypatch):
    sent = []
    monkeypatch.setattr(cli, "send_alert", lambda settings, text: sent.append(text))
    result = run("alert", "test")
    assert "Готово (канал: log)" in result.output
    assert len(sent) == 1

    monkeypatch.setattr(cli, "discover_chat_ids", lambda token: {})
    assert "Чатов не найдено" in run("alert", "chat-id").output
    monkeypatch.setattr(cli, "discover_chat_ids", lambda token: {5: "Ann"})
    assert "5  Ann" in run("alert", "chat-id").output


# ---------- migrations ----------

def test_migrate_up(monkeypatch):
    migrations = [SimpleNamespace(label="001_init"), SimpleNamespace(label="002_add_indexes")]

    def fake_up(report=None):
        for migration in migrations:
            report(migration)
        return migrations

    monkeypatch.setattr(cli, "migrate_up", fake_up)
    result = run("migrate", "up")
    assert "Применена: 001_init" in result.output
    assert "Применена: 002_add_indexes" in result.output

    monkeypatch.setattr(cli, "migrate_up", lambda report=None: [])
    assert "Нечего применять" in run("migrate", "up").output


def test_migrate_down_confirmation(monkeypatch):
    ran = []
    plan = [SimpleNamespace(label="002_add_indexes")]
    monkeypatch.setattr(cli, "plan_down", lambda steps: plan)
    monkeypatch.setattr(cli, "run_down", lambda items, report=None: ran.extend(items))

    cancelled = run("migrate", "down", input="n\n")
    assert cancelled.exit_code == 1
    assert ran == []

    assert run("migrate", "down", "--yes").exit_code == 0
    assert ran == plan

    monkeypatch.setattr(cli, "plan_down", lambda steps: [])
    assert "Нет применённых миграций" in run("migrate", "down", "--yes").output


def test_migrate_status_and_new(monkeypatch):
    monkeypatch.setattr(cli, "migration_status", lambda: [])
    assert "Миграций нет" in run("migrate", "status").output

    monkeypatch.setattr(
        cli, "migration_status",
        lambda: [("001", "init", "применена", "2026-12-09 12:00:00", "axiva")],
    )
    assert "применена" in run("migrate", "status").output

    monkeypatch.setattr(cli, "new_migration", lambda name: Path("migrations/003_x.sql"))
    assert "003_x.sql" in run("migrate", "new", "x").output
