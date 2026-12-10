import pytest

from dbadmin.db import DbAdminError
from dbadmin.migrations import load_migrations, new_migration, parse_migration

GOOD = """-- заголовок

-- migrate:up
CREATE TABLE t (id int);

-- migrate:down
DROP TABLE t;
"""


def write(directory, name, text=GOOD):
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def test_parse_migration_splits_sections(tmp_path):
    migration = parse_migration(write(tmp_path, "001_init.sql"))
    assert (migration.version, migration.name) == (1, "init")
    assert migration.up == "CREATE TABLE t (id int);"
    assert migration.down == "DROP TABLE t;"
    assert migration.label == "001_init"


@pytest.mark.parametrize(
    "text",
    [
        "SELECT 1;",
        "-- migrate:up\nSELECT 1;",
        "-- migrate:down\nSELECT 1;\n-- migrate:up\nSELECT 2;",
        "-- migrate:up\n\n-- migrate:down\nSELECT 1;",
        "-- migrate:up\nSELECT 1;\n-- migrate:down\n-- только комментарий",
    ],
)
def test_parse_migration_rejects_bad_files(tmp_path, text):
    with pytest.raises(DbAdminError):
        parse_migration(write(tmp_path, "001_x.sql", text))


def test_bad_file_name_is_rejected(tmp_path):
    with pytest.raises(DbAdminError):
        parse_migration(write(tmp_path, "init.sql"))


def test_load_migrations_sorted_and_rejects_duplicates(tmp_path):
    write(tmp_path, "002_b.sql")
    write(tmp_path, "001_a.sql")
    assert [m.version for m in load_migrations(tmp_path)] == [1, 2]

    write(tmp_path, "002_c.sql")
    with pytest.raises(DbAdminError):
        load_migrations(tmp_path)


def test_new_migration_takes_next_number(tmp_path):
    write(tmp_path, "001_init.sql")
    path = new_migration("add_sku", tmp_path)
    assert path.name == "002_add_sku.sql"
    with pytest.raises(DbAdminError):  # шаблон намеренно пустой до заполнения
        parse_migration(path)
