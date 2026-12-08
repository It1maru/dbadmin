from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from .audit import logger, write_audit
from .backup import create_backup
from .config import ConfigError, get_settings

JOB_NAME = "backup scheduled"


def run_backup_job() -> None:
    """Плановая резервная копия. Ошибка не должна останавливать планировщик."""
    try:
        path, removed = create_backup()
    except Exception as e:
        logger.error("Плановая копия не создана: %s", e)
        write_audit(JOB_NAME, {}, "error", str(e))
        return
    logger.info("Плановая копия создана: %s", path.name)
    write_audit(JOB_NAME, {"file": path.name, "rotated": len(removed)}, "success")


def build_scheduler() -> BlockingScheduler:
    s = get_settings()
    try:
        trigger = CronTrigger.from_crontab(s.backup_cron)
    except ValueError as e:
        raise ConfigError(f"Неверное расписание BACKUP_CRON «{s.backup_cron}»: {e}") from e

    scheduler = BlockingScheduler()
    scheduler.add_job(
        run_backup_job, trigger, id="backup", max_instances=1, coalesce=True
    )
    return scheduler