import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from .audit import logger, write_audit
from .config import ROOT, Settings, get_settings
from .db import DbAdminError, connect
from .monitor import disk_usage, fetch_sessions, human_duration, last_backup_info

STATE_FILE = ROOT / "logs" / "alert_state.json"
BACKUP_COMMANDS = ["backup create", "backup scheduled"]


# Антиспам

def load_state() -> dict[str, str]:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def save_state(state: dict[str, str]) -> None:
    STATE_FILE.parent.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def should_send(state: dict[str, str], key: str, now: datetime, cooldown: timedelta) -> bool:
    last = state.get(key)
    if last is None:
        return True
    try:
        return now - datetime.fromisoformat(last) >= cooldown
    except ValueError:
        return True


# Проверка условий

def collect_problems(s: Settings) -> dict[str, str]:
    """Возвращает найденные проблемы: ключ -> текст оповещения."""
    problems: dict[str, str] = {}

    # 1. Диск сервера БД
    try:
        _, _, _, percent = disk_usage()
        if percent > s.alert_disk_percent:
            problems["disk"] = (
                f"Диск сервера БД заполнен на {percent:.0f}% (порог {s.alert_disk_percent}%)"
            )
    except DbAdminError as e:
        logger.warning("Проверка диска не выполнена: %s", e)

    # 2. Возраст последней копии
    info = last_backup_info()
    if info is None:
        problems["backup_stale"] = "Резервных копий нет"
    elif info[1] > s.alert_backup_max_age_hours * 3600:
        problems["backup_stale"] = (
            f"Последняя резервная копия старше {s.alert_backup_max_age_hours} ч "
            f"({human_duration(info[1])} назад)"
        )

    # 3 и 4. База: доступность, долгие запросы, результат последней попытки копии
    try:
        with connect() as conn:
            slow = fetch_sessions(conn, min_seconds=s.alert_slow_query_seconds)
            has_audit = conn.execute(
                "SELECT to_regclass('public.admin_audit_log') IS NOT NULL"
            ).fetchone()[0]
            last_attempt = None
            if has_audit:
                last_attempt = conn.execute(
                    "SELECT result, error_text FROM admin_audit_log "
                    "WHERE command = ANY(%s) ORDER BY ts DESC, id DESC LIMIT 1",
                    (BACKUP_COMMANDS,),
                ).fetchone()
    except DbAdminError as e:
        lines = str(e).splitlines()
        problems["db_down"] = f"База данных недоступна: {lines[0] if lines else 'нет подключения'}"
        return problems

    if slow:
        longest = max(row[4] for row in slow)
        pids = ", ".join(str(row[0]) for row in slow[:5])
        problems["slow_queries"] = (
            f"Запросов дольше {s.alert_slow_query_seconds} с: {len(slow)} "
            f"(самый долгий {human_duration(longest)}, PID {pids})"
        )
    if last_attempt and last_attempt[0] == "error":
        reason = " ".join((last_attempt[1] or "без текста ошибки").split())[:150]
        problems["backup_failed"] = f"Последняя резервная копия завершилась ошибкой: {reason}"
    return problems


# Канал оповещения

def _telegram_request(token: str, method: str, params: dict | None = None) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = urllib.parse.urlencode(params).encode() if params else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:  # в описании ошибки токена нет
        try:
            description = json.loads(e.read().decode("utf-8")).get("description", "")
        except (ValueError, OSError):
            description = ""
        raise DbAdminError(
            f"Telegram вернул ошибку HTTP {e.code}: {description or 'без описания'}"
        ) from None
    except (urllib.error.URLError, OSError, ValueError):
        raise DbAdminError(
            "Не удалось связаться с Telegram (проверьте интернет и доступность telegram.org)"
        ) from None


def discover_chat_ids(token: str) -> dict[int, str]:
    """Чаты, которые писали боту: id -> название. Сначала напишите боту сообщение."""
    if not token:
        raise DbAdminError("Сначала укажите TELEGRAM_BOT_TOKEN в .env")
    data = _telegram_request(token, "getUpdates")
    chats: dict[int, str] = {}
    for update in data.get("result", []):
        message = update.get("message") or update.get("channel_post") or {}
        chat = message.get("chat")
        if chat:
            chats[chat["id"]] = chat.get("title") or chat.get("username") or chat.get("first_name") or "?"
    return chats


def send_alert(s: Settings, text: str) -> None:
    message = f"⚠️ dbadmin / {s.dbname}: {text}"
    logger.warning("ALERT: %s", text)
    if s.alert_channel == "log":
        return
    if s.alert_channel != "telegram":
        raise DbAdminError("ALERT_CHANNEL должен быть telegram или log")
    if not s.telegram_token or not s.telegram_chat_id:
        raise DbAdminError("Для Telegram нужны TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID в .env")
    result = _telegram_request(
        s.telegram_token, "sendMessage", {"chat_id": s.telegram_chat_id, "text": message}
    )
    if not result.get("ok"):
        raise DbAdminError("Telegram не принял сообщение")


# Одна проверка целиком

def run_checks(s: Settings | None = None, now: datetime | None = None) -> tuple[dict, list[str]]:
    """Находит проблемы и рассылает оповещения с учётом антиспама.

    Возвращает (все найденные проблемы, тексты реально отправленных)."""
    s = s or get_settings()
    now = now or datetime.now()
    cooldown = timedelta(minutes=s.alert_cooldown_minutes)
    state = load_state()
    problems = collect_problems(s)
    sent: list[str] = []

    for key, text in problems.items():
        if not should_send(state, key, now, cooldown):
            logger.info("Оповещение %s пропущено (антиспам)", key)
            continue
        try:
            send_alert(s, text)
        except DbAdminError as e:
            logger.error("Оповещение %s не отправлено: %s", key, e)
            continue  # время не запоминаем: следующая проверка попробует снова
        state[key] = now.isoformat(timespec="seconds")
        sent.append(text)
        write_audit("alert", {"problem": key}, "success")

    save_state(state)
    return problems, sent
