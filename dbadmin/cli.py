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
app.add_typer(audit_app, name="audit")
app.add_typer(backup_app, name="backup")
app.add_typer(scheduler_app, name="scheduler")
app.add_typer(user_app, name="user")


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


@app.command()
@audited("status")
def status() -> None:
    """Проверить подключение к БД и показать краткую информацию."""
    with connect() as conn:
        version = conn.execute("SELECT version()").fetchone()[0]
        size = conn.execute(
            "SELECT pg_size_pretty(pg_database_size(current_database()))"
        ).fetchone()[0]
        tables = conn.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'"
        ).fetchone()[0]

    typer.secho("OK: подключение работает", fg=typer.colors.GREEN)
    typer.echo(f"Версия:  {version}")
    typer.echo(f"Размер:  {size}")
    typer.echo(f"Таблиц:  {tables}")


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