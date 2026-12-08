from pathlib import Path

import pytest

from dbadmin import scheduler
from dbadmin.config import ConfigError, Settings


def make_settings(cron: str) -> Settings:
    return Settings(
        host="h", port=5432, dbname="technosklad", user="u", password="p",
        backup_dir=Path("."), backup_keep=7, backup_cron=cron,
    )


def test_build_scheduler_registers_backup_job(monkeypatch):
    monkeypatch.setattr(scheduler, "get_settings", lambda: make_settings("0 2 * * *"))
    jobs = scheduler.build_scheduler().get_jobs()
    assert [job.id for job in jobs] == ["backup"]


def test_invalid_cron_gives_config_error(monkeypatch):
    monkeypatch.setattr(scheduler, "get_settings", lambda: make_settings("not a cron"))
    with pytest.raises(ConfigError):
        scheduler.build_scheduler()