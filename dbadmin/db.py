import psycopg

from .config import get_settings


class DbAdminError(Exception):
    """error show"""


def connect(autocommit: bool = False, dbname: str | None = None) -> psycopg.Connection:
    s = get_settings()
    try:
        return psycopg.connect(
            host=s.host,
            port=s.port,
            dbname=dbname or s.dbname,
            user=s.user,
            password=s.password,
            connect_timeout=5,
            autocommit=autocommit,
        )
    except psycopg.OperationalError as e:
        raise DbAdminError(f"Не удалось подключиться к БД: {e}") from e
