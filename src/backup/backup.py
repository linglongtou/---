"""GitHub 定时备份：打包 -> 敏感扫描 -> （可选）git push，默认 dry-run。"""
import json
import logging
import tarfile
import time
from datetime import datetime
from pathlib import Path

import config
from backup import sensitive

logger = logging.getLogger("backup")

INCLUDE_PATTERNS = [
    "src/**/*.py", "requirements.txt", "Dockerfile", "docker-compose.yml", ".env.example",
    ".gitignore", ".gitattributes", "*.sh", "*.ps1", "docs/*.md",
    "web/*", "mobile/*",
    "resource/dict/*.json", "resource/*.json", "data/corpus/*", "data/inbox/*",
    "data/structured/*",
]
EXCLUDE_SUFFIX = {".pt", ".pth", ".log", ".pyc", ".tgz", ".gz"}
EXCLUDE_NAMES = {".env"}
EXCLUDE_DIRS = {"models", "backups", "__pycache__", ".git", "logs"}


def collect_files() -> list:
    files, seen = [], set()
    for pattern in INCLUDE_PATTERNS:
        for path in config.BASE_DIR.glob(pattern):
            if not path.is_file():
                continue
            rel_parts = set(path.relative_to(config.BASE_DIR).parts)
            if path.name in EXCLUDE_NAMES or path.suffix in EXCLUDE_SUFFIX or rel_parts & EXCLUDE_DIRS:
                continue
            if path in seen:
                continue
            seen.add(path)
            files.append(path)
    return sorted(files)


def export_assets() -> list:
    """导出题库与脱敏日志摘要，作为备份包的一部分。"""
    out_dir = config.BACKUP_DIR / "export"
    out_dir.mkdir(parents=True, exist_ok=True)
    exported = []
    try:
        from kb.question_bank import load_questions

        qb_path = out_dir / "question_bank.json"
        qb_path.write_text(json.dumps(load_questions(), ensure_ascii=False, indent=2), encoding="utf-8")
        exported.append(qb_path)
    except Exception as exc:
        logger.warning("export question bank failed: %s", exc)
    try:
        from pymongo import MongoClient

        client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=3000)
        rows = list(client[config.MONGO_DB]["qa_logs"].find({}, {"_id": 0}).sort("time", -1).limit(200))
        client.close()
        summary = [{
            "time": r.get("time"),
            "question": sensitive.redact_text(r.get("question", "")),
            "intent": r.get("intent"),
            "status": r.get("status"),
            "entity": r.get("entity"),
            "total_ms": (r.get("timings") or {}).get("total"),
        } for r in rows]
        qa_path = out_dir / "qa_logs_summary.json"
        qa_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        exported.append(qa_path)
    except Exception as exc:
        logger.warning("export qa logs failed: %s", exc)
    return exported


def make_tar(files: list) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    package = config.BACKUP_DIR / f"backup-{stamp}.tar.gz"
    with tarfile.open(package, "w:gz") as tar:
        for path in files:
            tar.add(path, arcname=str(path.relative_to(config.BASE_DIR)))
    return package


def _save_status(payload: dict):
    with (config.LOG_DIR / "backup_status.json").open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    with (config.LOG_DIR / "backup-alert.log").open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")


def status() -> dict:
    path = config.LOG_DIR / "backup_status.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"status": "never_run", "dry_run": config.BACKUP_DRY_RUN}


def run_backup() -> dict:
    started = time.time()
    files = collect_files() + export_assets()
    report = sensitive.scan_files(files)
    payload = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "dry_run": config.BACKUP_DRY_RUN,
        "files": len(files),
        "hits": report,
        "duration_ms": 0,
    }
    if report:
        payload.update({"status": "blocked", "reason": "sensitive_scan_hit"})
        payload["duration_ms"] = int((time.time() - started) * 1000)
        _save_status(payload)
        logger.error("backup blocked by sensitive scan: %s", len(report))
        return payload

    package = make_tar(files)
    payload["package"] = str(package.relative_to(config.BASE_DIR))
    if config.BACKUP_DRY_RUN:
        payload["status"] = "dry_run"
        payload["duration_ms"] = int((time.time() - started) * 1000)
        _save_status(payload)
        logger.info("backup dry-run package=%s", package)
        return payload

    if not config.BACKUP_REPO:
        payload.update({"status": "failed", "reason": "BACKUP_REPO 未配置"})
        payload["duration_ms"] = int((time.time() - started) * 1000)
        _save_status(payload)
        return payload

    try:
        commit = _git_push(files)
        payload.update({"status": "pushed", "commit": commit})
    except Exception as exc:
        payload.update({"status": "failed", "reason": str(exc)})
    payload["duration_ms"] = int((time.time() - started) * 1000)
    _save_status(payload)
    return payload


def _git_push(files: list) -> str:
    """把备份文件同步到工作目录并推送到私有仓库；凭据由环境变量注入，不落仓库。"""
    import shutil

    workdir = config.BACKUP_WORKDIR
    workdir.mkdir(parents=True, exist_ok=True)
    for path in files:
        target = workdir / path.relative_to(config.BASE_DIR)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    from git import Repo

    if not (workdir / ".git").exists():
        repo = Repo.init(workdir)
        if config.BACKUP_REPO:
            repo.create_remote("origin", config.BACKUP_REPO)
    else:
        repo = Repo(workdir)
    repo.git.add(A=True)
    # 容器内 GnuTLS 走 HTTP/2 会中断 TLS 连接（recv error -110），固定 HTTP/1.1
    repo.git.config("http.version", "HTTP/1.1")
    commit = repo.index.commit(f"backup: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    if repo.remotes:
        # 备份推独立分支，避免与代码分支互相覆盖
        repo.remotes.origin.push(refspec=f"HEAD:refs/heads/{config.BACKUP_BRANCH}")
    return commit.hexsha[:8]
