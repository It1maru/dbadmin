from types import SimpleNamespace

import psycopg


class FakeResult:
    def __init__(self, rows):
        self._rows = list(rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


def query_text(query) -> str:
    return query if isinstance(query, str) else query.as_string()


class FakeConn:
    """Подставное подключение: запоминает запросы и отдаёт заготовленные ответы.

    answers: пары (фрагмент текста запроса в нижнем регистре, строки результата).
    Подходит первая пара, чей фрагмент есть в запросе."""

    def __init__(self, answers=None, fail_on=None):
        self.answers = answers or []
        self.fail_on = fail_on
        self.calls = []
        self.info = SimpleNamespace(dbname="technosklad")

    @property
    def queries(self):
        return [text for text, _ in self.calls]

    def execute(self, query, params=None):
        text = query_text(query)
        self.calls.append((text, params))
        if self.fail_on and self.fail_on in text:
            raise psycopg.Error("division by zero")
        lowered = text.lower()
        for needle, rows in self.answers:
            if needle in lowered:
                return FakeResult(rows)
        return FakeResult([])

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False
