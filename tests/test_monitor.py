from pathlib import Path

import pytest

from dbadmin import monitor
from dbadmin.config import Settings
from dbadmin.db import DbAdminError
from dbadmin.monitor import clean_query, human_duration, parse_df


def test_clean_query_masks_passwords_and_shortens():
    query = "CREATE ROLE ivanov LOGIN PASSWORD 'secret123'"
    cleaned = clean_query(query)
    assert "secret123" not in cleaned
    assert "'***'" in cleaned
    assert len(clean_query("SELECT " + "x" * 500)) <= 60


def test_human_duration():
    assert human_duration(5) == "5 с"
    assert human_duration(125) == "2 мин 5 с"
    assert human_duration(3 * 3600 + 120) == "3 ч 2 мин"


def test_parse_df():
    output = (
        "Filesystem 1024-blocks Used Available Capacity Mounted on\n"
        "/dev/sda 1000 400 600 40% /data\n"
    )
    total, used, free, percent = parse_df(output)
    assert (total, used, free) == (1000 * 1024, 400 * 1024, 600 * 1024)
    assert percent == pytest.approx(40.0)


def test_parse_df_rejects_garbage():
    with pytest.raises(DbAdminError):
        parse_df("garbage")

def test_disk_usage_uses_disk_path_without_container(tmp_path, monkeypatch):
    settings = Settings(
        host="h", port=5432, dbname="d", user="u", password="p",
        backup_dir=Path("."), backup_keep=7, disk_path=str(tmp_path),
    )
    monkeypatch.setattr(monitor, "get_settings", lambda: settings)
    total, used, free, percent = monitor.disk_usage()
    assert total > 0
    assert 0 <= percent <= 100
