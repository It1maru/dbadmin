import json
from datetime import datetime

import pytest
import typer
from helpers import FakeConn

from dbadmin import audit
from dbadmin.config import ConfigError
from dbadmin.db import DbAdminError


@pytest.fixture
def records(monkeypatch):
    calls = []

    def fake_write(command, params, result, error_text=None):
        calls.append((command, params, result, error_text))

    monkeypatch.setattr(audit, "write_audit", fake_write)
    return calls


def test_audited_records_success_with_params(records):
    @audit.audited("demo")
    def run(name, password="x"):
        return 42

    assert run("a", password="secret") == 42
    assert records == [("demo", {"name": "a", "password": "secret"}, "success", None)]


@pytest.mark.parametrize(
    ("error", "code", "text"),
    [
        (DbAdminError("нет связи"), 1, "нет связи"),
        (ConfigError("нет .env"), 1, "нет .env"),
        (ValueError("boom"), 2, "ValueError: boom"),
    ],
)
def test_audited_turns_errors_into_exit_codes(records, error, code, text):
    @audit.audited("demo")
    def run():
        raise error

    with pytest.raises(typer.Exit) as exc_info:
        run()
    assert exc_info.value.exit_code == code
    assert records == [("demo", {}, "error", text)]


def test_audited_logs_exit_codes(records):
    @audit.audited("demo")
    def failing():
        raise typer.Exit(code=3)

    @audit.audited("demo")
    def fine():
        raise typer.Exit(code=0)

    with pytest.raises(typer.Exit):
        failing()
    with pytest.raises(typer.Exit):
        fine()
    assert records[0][2:] == ("error", "exit code 3")
    assert records[1][2:] == ("success", None)


def test_audited_abort_is_cancellation(records):
    @audit.audited("demo")
    def run():
        raise typer.Abort()

    with pytest.raises(typer.Exit) as exc_info:
        run()
    assert exc_info.value.exit_code == 1
    assert records[0][2:] == ("error", "Отменено пользователем")


def test_audited_without_logging_writes_nothing(records):
    @audit.audited("demo", log=False)
    def run():
        return "ok"

    assert run() == "ok"
    assert records == []


def test_write_audit_masks_secrets_and_inserts(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr(audit, "connect", lambda *args, **kwargs: conn)
    monkeypatch.setattr(audit, "_table_ready", False)

    audit.write_audit("user create", {"name": "ivanov", "password": "secret"}, "success")

    inserts = [call for call in conn.calls if call[0].startswith("INSERT INTO admin_audit_log")]
    assert len(inserts) == 1
    params = inserts[0][1]
    assert params[1] == "user create"
    assert json.loads(params[2]) == {"name": "ivanov", "password": "***"}
    assert params[3] == "success"


def test_write_audit_does_not_raise_when_db_is_down(monkeypatch):
    def broken(*args, **kwargs):
        raise DbAdminError("база недоступна")

    monkeypatch.setattr(audit, "connect", broken)
    audit.write_audit("backup create", {}, "error", "x")  # не должно упасть


def test_fetch_log_builds_filters(monkeypatch):
    rows = [("ts", "axiva", "status", "success", {}, None)]
    conn = FakeConn(answers=[("select ts", rows)])
    monkeypatch.setattr(audit, "connect", lambda *args, **kwargs: conn)
    monkeypatch.setattr(audit, "_table_ready", True)

    result = audit.fetch_log(
        admin="axiva",
        command="status",
        since=datetime(2026, 12, 1),
        until=datetime(2026, 12, 9),
        limit=5,
    )

    assert result == rows
    text, params = conn.calls[-1]
    assert "admin_name = %s" in text
    assert "command = %s" in text
    assert "ts >= %s" in text
    assert "interval '1 day'" in text
    assert params[0] == "axiva"
    assert params[-1] == 5
