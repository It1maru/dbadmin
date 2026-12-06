import typer

from .config import ConfigError
from .db import DbAdminError, connect

app = typer.Typer(help="dbadmin — утилита администратора БД technosklad")

@app.callback()
def main() -> None:
    """Admin tool"""

@app.command()
def status() -> None:
    """Проверить подключение к БД и показать краткую информацию."""
    try:
        with connect() as conn:
            version = conn.execute("SELECT version()").fetchone()[0]
            size = conn.execute(
                "SELECT pg_size_pretty(pg_database_size(current_database()))"
            ).fetchone()[0]
            tables = conn.execute(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema = 'public'"
            ).fetchone()[0]
    except (DbAdminError, ConfigError) as e:
        typer.secho(f"Ошибка: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    typer.secho("OK: подключение работает", fg=typer.colors.GREEN)
    typer.echo(f"Версия:  {version}")
    typer.echo(f"Размер:  {size}")
    typer.echo(f"Таблиц:  {tables}")