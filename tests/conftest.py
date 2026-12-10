import logging

import pytest

# Должно выполниться до импорта dbadmin.audit: тогда файловый обработчик
# не создаётся, и тесты не пишут в logs/dbadmin.log
logging.getLogger("dbadmin").addHandler(logging.NullHandler())


@pytest.fixture(autouse=True)
def safe_environment(monkeypatch):
    """Тесты не читают настоящие пароли и не отправляют сообщения в Telegram."""
    values = {
        "DB_NAME": "technosklad",
        "DB_ADMIN_USER": "dbadmin",
        "DB_ADMIN_PASSWORD": "test-password",
        "DB_HOST": "localhost",
        "DB_PORT": "5432",
        "PG_CONTAINER": "",
        "ALERT_CHANNEL": "log",
        "TELEGRAM_BOT_TOKEN": "",
        "TELEGRAM_CHAT_ID": "",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
