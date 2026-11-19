"""常驻进程：APScheduler 定时备份 / 定时同步 + watchdog 监听 data/inbox。"""
import threading
import time

from apscheduler.schedulers.background import BackgroundScheduler
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from backup.backup import init_ssh, run_backup
from config import BACKUP_CRON_HOUR, INBOX_DIR, KB_ENABLE_WATCHDOG, KB_SYNC_INTERVAL_MIN
from kb.auto_add import sync_once
from rag import store

_sync_lock = threading.Lock()


def safe_sync() -> None:
    """watchdog 事件密集，做去抖 + 串行，避免并发重复编码。"""
    if not _sync_lock.acquire(blocking=False):
        return
    try:
        sync_once()
    except Exception as exc:
        print(f"[kb] sync failed: {exc}")
    finally:
        _sync_lock.release()


class _InboxHandler(FileSystemEventHandler):
    def on_created(self, event):
        if not event.is_directory:
            safe_sync()

    def on_modified(self, event):
        if not event.is_directory:
            safe_sync()


def main() -> None:
    try:
        store.init_collection()
    except Exception as exc:
        print(f"[startup] qdrant 未就绪: {exc}")
    init_ssh()
    safe_sync()

    scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    scheduler.add_job(run_backup, "cron", hour=BACKUP_CRON_HOUR, minute=0, id="backup")
    scheduler.add_job(safe_sync, "interval", minutes=KB_SYNC_INTERVAL_MIN, id="kb_sync")
    scheduler.start()
    print(f"[backup] cron 每天 {BACKUP_CRON_HOUR}:00；kb 同步每 {KB_SYNC_INTERVAL_MIN} 分钟")

    observer = None
    if KB_ENABLE_WATCHDOG:
        observer = Observer()
        observer.schedule(_InboxHandler(), str(INBOX_DIR), recursive=False)
        observer.start()
        print(f"[kb] watchdog 监听 {INBOX_DIR}")

    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        scheduler.shutdown(wait=False)
        if observer:
            observer.stop()


if __name__ == "__main__":
    main()
