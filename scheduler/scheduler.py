"""
APScheduler-based recurring scheduler for the pension pipeline.

Runs the full pipeline on a cron schedule without any external daemon.
Invoke via: python -m cli.main schedule --mode daily|weekly
"""

import logging

from config import settings

logger = logging.getLogger(__name__)


def start(mode: str = settings.SCHEDULE_MODE) -> None:
    """
    Start the blocking scheduler. Runs until interrupted (Ctrl-C or SIGTERM).

    Args:
        mode: "daily"  — fires every day at settings.SCHEDULE_HOUR (default 02:00)
              "weekly" — fires every Monday at settings.SCHEDULE_HOUR
    """
    try:
        from apscheduler.schedulers.blocking import BlockingScheduler
    except ImportError:
        raise RuntimeError("apscheduler not installed — run: pip install apscheduler")

    from pipeline.orchestrator import run_pipeline

    scheduler = BlockingScheduler(timezone="UTC")

    if mode == "weekly":
        trigger_kwargs = {
            "day_of_week": "mon",
            "hour": settings.SCHEDULE_HOUR,
            "minute": 0,
        }
        schedule_desc = f"weekly on Monday at {settings.SCHEDULE_HOUR:02d}:00 UTC"
    else:
        trigger_kwargs = {
            "hour": settings.SCHEDULE_HOUR,
            "minute": 0,
        }
        schedule_desc = f"daily at {settings.SCHEDULE_HOUR:02d}:00 UTC"

    scheduler.add_job(
        run_pipeline,
        trigger="cron",
        id="pension_pipeline",
        name="Pension pipeline run",
        **trigger_kwargs,
    )

    logger.info("Scheduler started — mode=%s, runs %s", mode, schedule_desc)
    logger.info("Press Ctrl-C to stop.")

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Scheduler stopped.")
