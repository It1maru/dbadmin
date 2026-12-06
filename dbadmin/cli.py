from datetime import datetime
from typing import Optional

import typer

from .audit import audited, fetch_log
from .db import connect

app = typer.Typer(help="dbadmin — утилита администратора БД technosklad")
audit_app = typer.Typer(help="Журнал действий администраторов")
app.add_typer(audit_app, name="audit")

@app.callback()
def main() -> None:
    """Admin tool"""

@audit_app.callback()
def audit_group() -> None:
    """Audit log"""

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
        line = f"{ts:%Y-%m-%d %H:%M:%S}  {admin_name:<12} {cmd:<12} {result:<8}"
        if params:
            line += f" {params}"
        if error_text:
            line += f"  ошибка: {error_text}"
        typer.echo(line)