from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .alerts import run_checks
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


def run_alert_job() -> None:
    """Проверка условий оповещения. Сбой проверки не должен останавливать планировщик."""
    try:
        run_checks()
    except Exception as e:
        logger.error("Проверка оповещений не выполнена: %s", e)


def build_scheduler() -> BlockingScheduler:
    s = get_settings()
    try:
        trigger = CronTrigger.from_crontab(s.backup_cron)
    except ValueError as e:
        raise ConfigError(f"Неверное расписание BACKUP_CRON «{s.backup_cron}»: {e}") from e
    if not 1 <= s.alert_interval_minutes <= 5:
        raise ConfigError(
            "ALERT_INTERVAL_MINUTES должен быть от 1 до 5 "
            "(по ТЗ проверка выполняется не реже одного раза в 5 минут)"
        )

    scheduler = BlockingScheduler()
    scheduler.add_job(
        run_backup_job, trigger, id="backup", max_instances=1, coalesce=True
    )
    scheduler.add_job(
        run_alert_job,
        IntervalTrigger(minutes=s.alert_interval_minutes),
        id="alerts",
        max_instances=1,
        coalesce=True,
    )
    return scheduler
