from datetime import datetime, timedelta
from pathlib import Path

from dbadmin import alerts
from dbadmin.config import Settings
from dbadmin.db import DbAdminError


def make_settings() -> Settings:
    return Settings(
        host="h", port=5432, dbname="technosklad", user="u", password="p",
        backup_dir=Path("."), backup_keep=7,
    )


def patch_environment(monkeypatch, tmp_path, send):
    monkeypatch.setattr(alerts, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(alerts, "collect_problems", lambda s: {"disk": "диск заполнен"})
    monkeypatch.setattr(alerts, "write_audit", lambda *a, **k: None)
    monkeypatch.setattr(alerts, "send_alert", send)


def test_antispam_sends_once_per_cooldown(tmp_path, monkeypatch):
    sent = []
    patch_environment(monkeypatch, tmp_path, lambda s, text: sent.append(text))
    t0 = datetime(2026, 12, 9, 12, 0)

    alerts.run_checks(make_settings(), t0)
    alerts.run_checks(make_settings(), t0 + timedelta(minutes=10))
    assert len(sent) == 1

    alerts.run_checks(make_settings(), t0 + timedelta(minutes=31))
    assert len(sent) == 2


def test_failed_send_is_retried_next_time(tmp_path, monkeypatch):
    calls = []

    def flaky_send(s, text):
        calls.append(text)
        if len(calls) == 1:
            raise DbAdminError("нет сети")

    patch_environment(monkeypatch, tmp_path, flaky_send)
    t0 = datetime(2026, 12, 9, 12, 0)

    alerts.run_checks(make_settings(), t0)
    alerts.run_checks(make_settings(), t0 + timedelta(minutes=1))
    assert len(calls) == 2  # после неудачи пробуем снова

    alerts.run_checks(make_settings(), t0 + timedelta(minutes=2))
    assert len(calls) == 2  # после успеха снова действует антиспам
