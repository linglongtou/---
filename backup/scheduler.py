"""备份容器常驻调度：每天 BACKUP_CRON_HOUR 点执行一次备份。"""
import logging
import time

from apscheduler.schedulers.blocking import BlockingScheduler

import config
from backup.backup import run_backup

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("backup.scheduler")


def main():
    scheduler = BlockingScheduler(timezone="Asia/Shanghai")
    scheduler.add_job(run_backup, "cron", hour=config.BACKUP_CRON_HOUR, minute=0, id="github_backup")
    logger.info("backup scheduler started, cron hour=%s dry_run=%s", config.BACKUP_CRON_HOUR, config.BACKUP_DRY_RUN)
    # 容器启动后先跑一次，保证演示有可见产物
    try:
        run_backup()
    except Exception as exc:
        logger.warning("first backup failed: %s", exc)
    while True:
        try:
            scheduler.start()
        except (KeyboardInterrupt, SystemExit):
            break
        except Exception as exc:
            logger.warning("scheduler restart after error: %s", exc)
            time.sleep(5)


if __name__ == "__main__":
    main()
