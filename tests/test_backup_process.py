from types import SimpleNamespace

import pytest
from helpers import FakeConn

from dbadmin import backup
from dbadmin.config import Settings
from dbadmin.db import DbAdminError


def make_settings(tmp_path, container=""):
    return Settings(
        host="h", port=5432, dbname="technosklad", user="u", password="p",
        backup_dir=tmp_path, backup_keep=7, pg_container=container,
    )


def fake_dump_ok(cmd, **kwargs):
    kwargs["stdout"].write(b"dump")
    return SimpleNamespace(returncode=0, stderr=b"")


def test_human_size():
    assert backup.human_size(500) == "500 Б"
    assert backup.human_size(2048) == "2.0 КБ"
    assert backup.human_size(5 * 1024 * 1024) == "5.0 МБ"


def test_pg_command_in_container_and_direct(tmp_path):
    cmd, env = backup._pg_command(make_settings(tmp_path, "technosklad_db"), "pg_dump", "-Fc", "db")
    assert cmd[:4] == ["docker", "exec", "-i", "-e"]
    assert "technosklad_db" in cmd
    assert env["PGPASSWORD"] == "p"

    direct, _ = backup._pg_command(make_settings(tmp_path), "pg_dump", "-Fc", "db")
    assert direct[0] == "pg_dump"
    assert "-h" in direct


def test_create_backup_success(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "get_settings", lambda: make_settings(tmp_path))
    monkeypatch.setattr(backup.subprocess, "run", fake_dump_ok)

    path, removed = backup.create_backup()

    assert path.read_bytes() == b"dump"
    assert backup.NAME_RE.match(path.name)
    assert removed == []


def test_create_backup_failure_removes_partial_file(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "get_settings", lambda: make_settings(tmp_path))
    monkeypatch.setattr(
        backup.subprocess, "run",
        lambda cmd, **kwargs: SimpleNamespace(returncode=1, stderr=b"no such db"),
    )

    with pytest.raises(DbAdminError, match="no such db"):
        backup.create_backup("nonexistent")
    assert list(tmp_path.iterdir()) == []


def test_create_backup_without_docker(tmp_path, monkeypatch):
    def missing(cmd, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(backup, "get_settings", lambda: make_settings(tmp_path, "technosklad_db"))
    monkeypatch.setattr(backup.subprocess, "run", missing)

    with pytest.raises(DbAdminError, match="Не найдена программа"):
        backup.create_backup()
    assert list(tmp_path.iterdir()) == []


def test_interrupted_backup_leaves_no_file(tmp_path, monkeypatch):
    def interrupted(cmd, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(backup, "get_settings", lambda: make_settings(tmp_path))
    monkeypatch.setattr(backup.subprocess, "run", interrupted)

    with pytest.raises(KeyboardInterrupt):
        backup.create_backup()
    assert list(tmp_path.iterdir()) == []


def test_resolve_backup(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "get_settings", lambda: make_settings(tmp_path))
    with pytest.raises(DbAdminError):
        backup.resolve_backup(None)  # копий нет

    dump = tmp_path / "technosklad_2026-12-01_10-00-00.dump"
    dump.write_bytes(b"x")
    assert backup.resolve_backup(dump.name) == dump
    with pytest.raises(DbAdminError):
        backup.resolve_backup("missing.dump")


def test_empty_files_are_not_backups(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "get_settings", lambda: make_settings(tmp_path))
    (tmp_path / "technosklad_2026-12-01_10-00-00.dump").write_bytes(b"")
    good = tmp_path / "technosklad_2026-12-02_10-00-00.dump"
    good.write_bytes(b"x")

    assert backup.list_backups("technosklad") == [good]
    assert backup.resolve_backup(None) == good


def test_rotation_removes_empty_leftovers(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "get_settings", lambda: make_settings(tmp_path))
    empty = tmp_path / "technosklad_2026-12-01_10-00-00.dump"
    empty.write_bytes(b"")
    good = tmp_path / "technosklad_2026-12-02_10-00-00.dump"
    good.write_bytes(b"x")

    removed = backup.rotate("technosklad")

    assert removed == []
    assert not empty.exists()
    assert good.exists()


def test_restore_creates_missing_database(tmp_path, monkeypatch):
    dump = tmp_path / "technosklad_2026-12-01_10-00-00.dump"
    dump.write_bytes(b"x")
    created = []
    monkeypatch.setattr(backup, "get_settings", lambda: make_settings(tmp_path))
    monkeypatch.setattr(backup, "ensure_template_roles", lambda: None)
    monkeypatch.setattr(backup, "database_exists", lambda name: False)
    monkeypatch.setattr(backup, "create_database", created.append)
    monkeypatch.setattr(
        backup.subprocess, "run",
        lambda cmd, **kwargs: SimpleNamespace(returncode=0, stderr=b""),
    )

    seconds = backup.restore_backup(dump, "technosklad_restore")

    assert created == ["technosklad_restore"]
    assert seconds >= 0


def test_restore_failure_shows_pg_restore_message(tmp_path, monkeypatch):
    dump = tmp_path / "technosklad_2026-12-01_10-00-00.dump"
    dump.write_bytes(b"x")
    monkeypatch.setattr(backup, "get_settings", lambda: make_settings(tmp_path))
    monkeypatch.setattr(backup, "ensure_template_roles", lambda: None)
    monkeypatch.setattr(backup, "database_exists", lambda name: True)
    monkeypatch.setattr(backup, "_stash_audit", lambda name: False)
    monkeypatch.setattr(
        backup.subprocess, "run",
        lambda cmd, **kwargs: SimpleNamespace(returncode=1, stderr=b"bad archive"),
    )

    with pytest.raises(DbAdminError, match="bad archive"):
        backup.restore_backup(dump, "technosklad")


def test_restore_returns_audit_log_even_when_restore_fails(tmp_path, monkeypatch):
    dump = tmp_path / "technosklad_2026-12-01_10-00-00.dump"
    dump.write_bytes(b"x")
    returned = []
    monkeypatch.setattr(backup, "get_settings", lambda: make_settings(tmp_path))
    monkeypatch.setattr(backup, "ensure_template_roles", lambda: None)
    monkeypatch.setattr(backup, "database_exists", lambda name: True)
    monkeypatch.setattr(backup, "_stash_audit", lambda name: True)
    monkeypatch.setattr(backup, "_return_audit", returned.append)
    monkeypatch.setattr(
        backup.subprocess, "run",
        lambda cmd, **kwargs: SimpleNamespace(returncode=1, stderr=b"bad archive"),
    )

    with pytest.raises(DbAdminError):
        backup.restore_backup(dump, "technosklad")
    assert returned == ["technosklad"]


def test_stash_and_return_audit_use_expected_sql(monkeypatch):
    conn = FakeConn(answers=[("to_regclass", [(True,)])])
    monkeypatch.setattr(backup, "connect", lambda *args, **kwargs: conn)

    assert backup._stash_audit("technosklad") is True
    backup._return_audit("technosklad")

    text = " ".join(conn.queries)
    assert "CREATE TABLE admin_audit_log_keep AS SELECT * FROM admin_audit_log" in text
    assert "TRUNCATE admin_audit_log" in text
    assert "DROP TABLE admin_audit_log_keep" in text


def test_stash_audit_skips_database_without_journal(monkeypatch):
    conn = FakeConn(answers=[("to_regclass", [(False,)])])
    monkeypatch.setattr(backup, "connect", lambda *args, **kwargs: conn)

    assert backup._stash_audit("technosklad") is False


def test_database_helpers_use_expected_sql(monkeypatch):
    conn = FakeConn(answers=[("pg_database", [(1,)])])
    monkeypatch.setattr(backup, "connect", lambda *args, **kwargs: conn)

    assert backup.database_exists("technosklad") is True
    backup.create_database("new_db")
    backup.drop_database("old_db")

    assert 'CREATE DATABASE "new_db"' in conn.queries[1]
    assert 'DROP DATABASE IF EXISTS "old_db" WITH (FORCE)' in conn.queries[2]


def test_verify_backup_compares_counts(tmp_path, monkeypatch):
    source = FakeConn(
        answers=[("information_schema", [("clients",), ("orders",)]), ("count(*)", [(2,)])]
    )
    temp = FakeConn(answers=[("information_schema", [("clients",)]), ("count(*)", [(1,)])])
    dropped = []
    monkeypatch.setattr(backup, "restore_backup", lambda path, target: 0.0)
    monkeypatch.setattr(backup, "drop_database", dropped.append)
    monkeypatch.setattr(
        backup, "connect",
        lambda autocommit=False, dbname=None: (
            temp if dbname and dbname.startswith("verify_") else source
        ),
    )

    result = backup.verify_backup(tmp_path / "x.dump", "technosklad")

    assert result == [("clients", 2, 1), ("orders", 2, None)]
    assert len(dropped) == 1
    assert dropped[0].startswith("verify_")
