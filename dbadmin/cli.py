from datetime import datetime
from pathlib import Path
from typing import Optional

import typer

from .audit import audited, fetch_log
from .backup import (
    create_backup,
    database_exists,
    human_size,
    list_backups,
    resolve_backup,
    restore_backup,
    verify_backup,
)
from .config import ROOT, get_settings
from .db import DbAdminError, connect
from .migrations import migrate_up, migration_status, new_migration, plan_down, run_down
from .alerts import discover_chat_ids, run_checks, send_alert
from .monitor import (
    DEFAULT_SLOW_SECONDS,
    clean_query,
    database_sizes,
    disk_usage,
    fetch_locks,
    fetch_sessions,
    find_session,
    human_duration,
    last_backup_info,
    session_counts,
    terminate_session,
    top_tables,
)
from .scheduler import build_scheduler
from .users import (
    change_password,
    create_user,
    drop_user,
    export_registry,
    list_users,
    set_login,
)

app = typer.Typer(help="dbadmin — утилита администратора БД technosklad")
audit_app = typer.Typer(help="Журнал действий администраторов")
backup_app = typer.Typer(help="Резервное копирование и восстановление")
scheduler_app = typer.Typer(help="Задачи по расписанию")
user_app = typer.Typer(help="Пользователи и права")
session_app = typer.Typer(help="Сессии, долгие запросы и блокировки")
db_app = typer.Typer(help="Размеры баз и свободное место")
migrate_app = typer.Typer(help="Миграции схемы")
alert_app = typer.Typer(help="Оповещения")
app.add_typer(audit_app, name="audit")
app.add_typer(backup_app, name="backup")
app.add_typer(scheduler_app, name="scheduler")
app.add_typer(user_app, name="user")
app.add_typer(session_app, name="session")
app.add_typer(db_app, name="db")
app.add_typer(migrate_app, name="migrate")
app.add_typer(alert_app, name="alert")

@app.callback()
def main() -> None:
    """Утилита администратора БД."""


@audit_app.callback()
def audit_group() -> None:
    """Журнал действий администраторов."""


@backup_app.callback()
def backup_group() -> None:
    """Резервное копирование и восстановление."""


@scheduler_app.callback()
def scheduler_group() -> None:
    """Задачи по расписанию."""


@user_app.callback()
def user_group() -> None:
    """Пользователи и права."""


@session_app.callback()
def session_group() -> None:
    """Сессии, долгие запросы и блокировки."""


@db_app.callback()
def db_group() -> None:
    """Размеры баз и свободное место."""

@migrate_app.callback()
def migrate_group() -> None:
    """Миграции схемы."""
    
@alert_app.callback()
def alert_group() -> None:
    """Оповещения."""


# ---------- Общая сводка (3.7) ----------

@app.command()
@audited("status", log=False)
def status() -> None:
    """Сводка состояния: подключение, размер, сессии, диск, последняя копия."""
    with connect() as conn:
        version = conn.execute("SELECT version()").fetchone()[0]
        dbname, size = conn.execute(
            "SELECT current_database(), pg_size_pretty(pg_database_size(current_database()))"
        ).fetchone()
        tables = conn.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'"
        ).fetchone()[0]
        total, active, blocked, slow = session_counts(conn, DEFAULT_SLOW_SECONDS)

    try:
        _, _, free, percent = disk_usage()
        disk_text = f"свободно {human_size(free)}, занято {percent:.0f}%"
    except DbAdminError as e:
        disk_text = f"недоступно ({e})"

    info = last_backup_info()
    backup_text = "копий нет" if info is None else f"{info[0]}, {human_duration(info[1])} назад"

    typer.secho("OK: подключение работает", fg=typer.colors.GREEN)
    typer.echo(f"Версия:   {version}")
    typer.echo(f"База:      {dbname}, размер {size}, таблиц {tables}")
    sessions_text = (
        f"всего {total}, активных {active}, "
        f"заблокированных {blocked}, дольше {DEFAULT_SLOW_SECONDS} с: {slow}"
    )
    color = typer.colors.YELLOW if (blocked or slow) else None
    typer.echo("Сессии:   " + typer.style(sessions_text, fg=color))
    typer.echo(f"Диск:     {disk_text}")
    typer.echo(f"Копия:    {backup_text}")


# ---------- Журнал ----------

@audit_app.command("show")
@audited("audit show", log=False)
def audit_show(
    admin: Optional[str] = typer.Option(None, "--admin", help="Фильтр по администратору"),
    command: Optional[str] = typer.Option(None, "--command", help="Фильтр по команде"),
    since: Optional[datetime] = typer.Option(
        None, "--since", formats=["%Y-%m-%d"], help="С даты (ГГГГ-ММ-ДД)"
    ),
    until: Optional[datetime] = typer.Option(
        None, "--until", formats=["%Y-%m-%d"], help="По дату включительно (ГГГГ-ММ-ДД)"
    ),
    limit: int = typer.Option(20, "--limit", "-n", help="Сколько записей показать"),
) -> None:
    """Показать записи журнала с фильтрами."""
    rows = fetch_log(admin, command, since, until, limit)
    if not rows:
        typer.echo("Записей нет.")
        return
    for ts, admin_name, cmd, result, params, error_text in rows:
        line = f"{ts:%Y-%m-%d %H:%M:%S}  {admin_name:<12} {cmd:<16} {result:<8}"
        if params:
            line += f" {params}"
        if error_text:
            line += f"  ошибка: {error_text}"
        typer.echo(line)


# ---------- Резервные копии ----------

@backup_app.command("create")
@audited("backup create")
def backup_create(
    db: Optional[str] = typer.Option(None, "--db", help="Имя БД (по умолчанию из .env)"),
) -> None:
    """Создать сжатую резервную копию базы."""
    path, removed = create_backup(db)
    typer.secho(
        f"Копия создана: {path.name} ({human_size(path.stat().st_size)})",
        fg=typer.colors.GREEN,
    )
    if removed:
        typer.echo(f"Удалено старых копий (ротация): {len(removed)}")


@backup_app.command("list")
@audited("backup list", log=False)
def backup_list(
    db: Optional[str] = typer.Option(None, "--db", help="Только копии этой БД"),
) -> None:
    """Показать список копий с размером и датой."""
    items = list_backups(db)
    if not items:
        typer.echo("Копий нет.")
        return
    for p in items:
        st = p.stat()
        typer.echo(
            f"{p.name:<45} {human_size(st.st_size):>10}  "
            f"{datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M:%S}"
        )


@backup_app.command("restore")
@audited("backup restore")
def backup_restore(
    file: Optional[str] = typer.Argument(
        None, help="Имя или путь файла копии; без него берётся последняя"
    ),
    target: Optional[str] = typer.Option(
        None, "--target", help="В какую БД восстановить (по умолчанию из .env)"
    ),
    db: Optional[str] = typer.Option(
        None, "--db", help="Чью последнюю копию брать, если файл не указан"
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Не спрашивать подтверждение"),
) -> None:
    """Восстановить базу из копии."""
    path = resolve_backup(file, db)
    target_db = target or get_settings().dbname
    if database_exists(target_db) and not yes:
        typer.confirm(
            f"База «{target_db}» уже существует, её данные будут перезаписаны "
            f"из {path.name}. Продолжить?",
            abort=True,
        )
    seconds = restore_backup(path, target_db)
    typer.secho(
        f"Готово: {path.name} -> {target_db} за {seconds:.1f} с", fg=typer.colors.GREEN
    )


@backup_app.command("verify")
@audited("backup verify")
def backup_verify(
    file: Optional[str] = typer.Argument(
        None, help="Имя или путь файла копии; без него берётся последняя"
    ),
    db: Optional[str] = typer.Option(
        None, "--db", help="С какой базой сравнивать (по умолчанию из .env)"
    ),
) -> None:
    """Проверить копию: восстановить во временную БД и сравнить число строк."""
    source = db or get_settings().dbname
    path = resolve_backup(file, source)
    typer.echo(f"Проверяем {path.name} ...")

    rows = verify_backup(path, source)
    bad = []
    typer.echo(f"{'таблица':<16}{'в базе':>10}{'в копии':>10}")
    for table, in_db, in_copy in rows:
        copy_text = "нет" if in_copy is None else str(in_copy)
        ok = in_db == in_copy
        verdict = "OK" if ok else "РАСХОЖДЕНИЕ"
        typer.echo(f"{table:<16}{in_db:>10}{copy_text:>10}  {verdict}")
        if not ok:
            bad.append(table)

    if bad:
        raise DbAdminError(
            "Копия не прошла проверку, расхождения в таблицах: " + ", ".join(bad)
        )
    typer.secho("Копия корректна: число строк совпадает", fg=typer.colors.GREEN)


# ---------- Планировщик ----------

@scheduler_app.command("start")
@audited("scheduler start", log=False)
def scheduler_start() -> None:
    """Запустить планировщик (остановка: Ctrl+C)."""
    scheduler = build_scheduler()
    typer.echo(
        f"Планировщик запущен. Копия по расписанию: {get_settings().backup_cron}. "
        "Остановка: Ctrl+C"
    )
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        typer.echo("Планировщик остановлен.")


# ---------- Пользователи и права ----------

@user_app.command("create")
@audited("user create")
def user_create(
    name: str = typer.Argument(..., help="Имя пользователя"),
    role: str = typer.Option(..., "--role", help="Шаблон роли: app, analyst или dba"),
) -> None:
    """Создать пользователя с ролью из шаблона."""
    path = create_user(name, role)
    typer.secho(f"Пользователь «{name}» создан с ролью {role}", fg=typer.colors.GREEN)
    typer.echo(f"Пароль сохранён в файл: {path}")
    typer.echo("В консоль пароль не выводится. Передайте его пользователю и удалите файл.")


@user_app.command("block")
@audited("user block")
def user_block(name: str = typer.Argument(..., help="Имя пользователя")) -> None:
    """Заблокировать пользователя (NOLOGIN)."""
    set_login(name, enabled=False)
    typer.secho(f"Пользователь «{name}» заблокирован", fg=typer.colors.GREEN)


@user_app.command("unblock")
@audited("user unblock")
def user_unblock(name: str = typer.Argument(..., help="Имя пользователя")) -> None:
    """Разблокировать пользователя (LOGIN)."""
    set_login(name, enabled=True)
    typer.secho(f"Пользователь «{name}» разблокирован", fg=typer.colors.GREEN)


@user_app.command("password")
@audited("user password")
def user_password(name: str = typer.Argument(..., help="Имя пользователя")) -> None:
    """Сменить пароль на сгенерированный."""
    path = change_password(name)
    typer.secho(f"Пароль пользователя «{name}» изменён", fg=typer.colors.GREEN)
    typer.echo(f"Новый пароль сохранён в файл: {path}")


@user_app.command("drop")
@audited("user drop")
def user_drop(
    name: str = typer.Argument(..., help="Имя пользователя"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Не спрашивать подтверждение"),
) -> None:
    """Удалить пользователя."""
    if not yes:
        typer.confirm(f"Удалить пользователя «{name}»?", abort=True)
    drop_user(name)
    typer.secho(f"Пользователь «{name}» удалён", fg=typer.colors.GREEN)


@user_app.command("list")
@audited("user list", log=False)
def user_list() -> None:
    """Показать пользователей, статус входа и роли."""
    rows = list_users()
    if not rows:
        typer.echo("Пользователей нет.")
        return
    for name, can_login, is_super, roles in rows:
        status_text = "LOGIN" if can_login else "NOLOGIN"
        extra = "суперпользователь" if is_super else roles
        typer.echo(f"{name:<16} {status_text:<8} {extra}")


@user_app.command("export")
@audited("user export", log=False)
def user_export(
    output: Path = typer.Option(
        ROOT / "docs" / "access_registry.csv", "--output", "-o", help="Куда сохранить CSV"
    ),
) -> None:
    """Выгрузить реестр доступов в CSV."""
    count = export_registry(output)
    typer.secho(f"Реестр доступов выгружен ({count} польз.): {output}", fg=typer.colors.GREEN)


# ---------- Сессии и блокировки (М3) ----------

def _print_sessions(rows: list[tuple]) -> None:
    if not rows:
        typer.echo("Сессий нет.")
        return
    typer.echo(f"{'PID':<7}{'USER':<14}{'IP':<16}{'STATE':<22}{'ДЛИТ.':>11}  ЗАПРОС")
    for pid, user, ip, state, secs, query in rows:
        typer.echo(
            f"{pid:<7}{(user or '-'):<14}{ip:<16}{(state or '-'):<22}"
            f"{human_duration(secs):>11}  {clean_query(query)}"
        )


@session_app.command("list")
@audited("session list", log=False)
def session_list(
    active_only: bool = typer.Option(False, "--active-only", help="Скрыть сессии в состоянии idle"),
) -> None:
    """Список сессий текущей БД."""
    with connect() as conn:
        rows = fetch_sessions(conn, active_only=active_only)
    _print_sessions(rows)


@session_app.command("slow")
@audited("session slow", log=False)
def session_slow(
    threshold: int = typer.Option(
        DEFAULT_SLOW_SECONDS, "--threshold", "-t", help="Порог в секундах"
    ),
) -> None:
    """Запросы и транзакции, которые длятся дольше порога."""
    with connect() as conn:
        rows = fetch_sessions(conn, min_seconds=threshold)
    if not rows:
        typer.echo(f"Запросов дольше {threshold} с нет.")
        return
    _print_sessions(rows)


@session_app.command("locks")
@audited("session locks", log=False)
def session_locks() -> None:
    """Кто кого блокирует."""
    with connect() as conn:
        rows = fetch_locks(conn)
    if not rows:
        typer.echo("Блокировок нет.")
        return
    for pid, user, table, query, b_pid, b_user, b_state, b_query in rows:
        typer.echo(f"PID {pid} ({user}) ждёт таблицу {table}: {clean_query(query, 50)}")
        typer.echo(
            f"   блокирует PID {b_pid} ({b_user}, {b_state}): {clean_query(b_query, 50)}"
        )


@session_app.command("kill")
@audited("session kill")
def session_kill(
    pid: int = typer.Argument(..., help="PID сессии (смотрите в session list)"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Не спрашивать подтверждение"),
) -> None:
    """Принудительно завершить сессию."""
    _, user, state, query = find_session(pid)
    if not yes:
        typer.echo(
            f"Сессия {pid}: пользователь {user or '-'}, состояние {state or '-'}, "
            f"запрос: {clean_query(query)}"
        )
        typer.confirm("Завершить эту сессию?", abort=True)
    terminate_session(pid)
    typer.secho(f"Сессия {pid} завершена", fg=typer.colors.GREEN)


# ---------- Размеры и диск (М3) ----------

@db_app.command("size")
@audited("db size", log=False)
def db_size() -> None:
    """Размеры баз данных и 10 самых больших таблиц."""
    with connect() as conn:
        databases = database_sizes(conn)
        tables = top_tables(conn, 10)

    typer.echo("Базы данных:")
    for name, size in databases:
        typer.echo(f"  {name:<24} {human_size(size):>10}")
    typer.echo("Самые большие таблицы (с индексами):")
    if not tables:
        typer.echo("  таблиц нет")
    for name, size, rows in tables:
        typer.echo(f"  {name:<24} {human_size(size):>10}  ~{rows} строк")


@db_app.command("disk")
@audited("db disk", log=False)
def db_disk() -> None:
    """Свободное место на диске сервера БД."""
    total, used, free, percent = disk_usage()
    typer.echo(f"Всего:      {human_size(total)}")
    typer.echo(f"Занято:     {human_size(used)} ({percent:.0f}%)")
    typer.echo(f"Свободно:   {human_size(free)}")

    #  Оповещения (М4)
@alert_app.command("check")
@audited("alert check", log=False)
def alert_check() -> None:
    """Выполнить проверки один раз и разослать оповещения."""
    problems, sent = run_checks()
    if not problems:
        typer.secho("Проблем не найдено", fg=typer.colors.GREEN)
        return
    for text in problems.values():
        typer.secho(f"Проблема: {text}", fg=typer.colors.YELLOW)
    typer.echo(
        f"Отправлено оповещений: {len(sent)}, "
        f"пропущено (антиспам или сбой отправки): {len(problems) - len(sent)}"
    )

@alert_app.command("test")
@audited("alert test", log=False)
def alert_test() -> None:
    """Отправить тестовое сообщение в настроенный канал."""
    settings = get_settings()
    send_alert(settings, "тестовое сообщение, канал оповещений работает")
    typer.secho(f"Готово (канал: {settings.alert_channel})", fg=typer.colors.GREEN)

@alert_app.command("chat-id")
@audited("alert chat-id", log=False)
def alert_chat_id() -> None:
    """Найти ID чата с ботом (сначала напишите боту любое сообщение)."""
    chats = discover_chat_ids(get_settings().telegram_token)
    if not chats:
        typer.echo("Чатов не найдено. Откройте бота в Telegram, нажмите Start и повторите.")
        return
    for chat_id, title in chats.items():
        typer.echo(f"{chat_id}  {title}")

# Миграции (М5)

@migrate_app.command("up")
@audited("migrate up")
def migrate_up_command() -> None:
    """Применить все ожидающие миграции."""
    applied = migrate_up(
        report=lambda m: typer.secho(f"Применена: {m.label}", fg=typer.colors.GREEN)
    )
    if not applied:
        typer.echo("Нечего применять: схема актуальна")

@migrate_app.command("down")
@audited("migrate down")
def migrate_down_command(
    steps: int = typer.Option(1, "--steps", "-n", min=1, help="Сколько последних миграций откатить"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Не спрашивать подтверждение"),
) -> None:
    """Откатить последние применённые миграции."""
    plan = plan_down(steps)
    if not plan:
        typer.echo("Нет применённых миграций")
        return
    if not yes:
        names = ", ".join(m.label for m in plan)
        typer.confirm(
            f"Будут откачены миграции: {names}. Откат может удалить данные. Продолжить?",
            abort=True,
        )
    run_down(plan, report=lambda m: typer.secho(f"Откачена: {m.label}", fg=typer.colors.GREEN))

@migrate_app.command("status")
@audited("migrate status", log=False)
def migrate_status_command() -> None:
    """Показать, какие миграции применены и какие ожидают."""
    rows = migration_status()
    if not rows:
        typer.echo("Миграций нет (каталог migrations/ пуст).")
        return
    typer.echo(f"{'№':<5}{'Название':<26}{'Состояние':<12}{'Применена':<21}Автор")
    for number, name, state, applied_at, author in rows:
        typer.echo(f"{number:<5}{name:<26}{state:<12}{applied_at:<21}{author}")

@migrate_app.command("new")
@audited("migrate new")
def migrate_new_command(name: str = typer.Argument(..., help="Название, например add_sku")) -> None:
    """Создать пустой файл миграции со следующим номером."""
    path = new_migration(name)
    typer.secho(f"Создан файл: {path.name}", fg=typer.colors.GREEN)
    typer.echo("Заполните разделы up и down, затем выполните migrate up.")