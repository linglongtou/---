"""备份：打包代码 / 词典 / 语料 / 集合元数据，敏感扫描通过后可选推送 GitHub。"""
import json
import os
import shutil
import tarfile
import urllib.request
from datetime import datetime
from pathlib import Path

from config import (BACKUP_DIR, BACKUP_DRY_RUN, BACKUP_REPO, BACKUP_SSH_KEY, BASE_DIR,
                    COLLECTION, LOG_DIR, QDRANT_URL)
from backup.sensitive import scan_files
from rag import store

STAGING = BACKUP_DIR / "staging"
REPO_DIR = Path("/app/backup_repo") if Path("/app/backup_repo").parent.exists() else BACKUP_DIR / "workdir"

INCLUDE_DIRS = ("rag", "kb", "backup", "web", "mobile", "resource", "data/corpus", "data/inbox", "docs")
INCLUDE_FILES = (
    "docker-compose.yml", "Dockerfile", "requirements.txt", ".env.example", ".gitignore",
    ".gitattributes", ".dockerignore", "GUI.py", "config.py", "up.ps1", "up.sh",
    "verify.ps1", "verify.sh", "verify.py", "NOTES.md",
)


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(BASE_DIR))
    except ValueError:
        return path.name


def _excluded(path: Path) -> bool:
    if path.name == ".env" or path.suffix == ".pyc":
        return True
    return "__pycache__" in path.parts or "staging" in path.parts


def collect() -> list[Path]:
    files: list[Path] = []
    for name in INCLUDE_DIRS:
        base = BASE_DIR / name
        if base.is_dir():
            files.extend(p for p in base.rglob("*") if p.is_file() and not _excluded(p))
    for name in INCLUDE_FILES:
        path = BASE_DIR / name
        if path.is_file():
            files.append(path)
    return files


def _http_json(url: str, payload: dict | None = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.load(resp)


def export_artifacts() -> list[Path]:
    """导出 Qdrant 集合元数据与 payload、脱敏后的问答日志摘要。"""
    out_dir = STAGING / "export"
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    try:
        meta = _http_json(f"{QDRANT_URL}/collections/{COLLECTION}")
        points = _http_json(
            f"{QDRANT_URL}/collections/{COLLECTION}/points/scroll",
            {"limit": 1000, "with_payload": True, "with_vector": False},
        )
        path = out_dir / "qdrant_export.json"
        path.write_text(json.dumps({"meta": meta, "points": points}, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(path)
    except Exception:
        pass

    try:
        logs = list(store.db["qa_logs"].find({}, {"_id": 0}).sort("created_at", -1).limit(200))
        path = out_dir / "qa_logs_summary.json"
        path.write_text(json.dumps(logs, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        written.append(path)
    except Exception:
        pass

    return written


def make_tar(files: list[Path]) -> Path:
    package = BACKUP_DIR / f"backup-{datetime.now():%Y%m%d-%H%M%S}.tar.gz"
    with tarfile.open(package, "w:gz") as tar:
        for path in files:
            tar.add(path, arcname=_rel(path))
    return package


def init_ssh() -> bool:
    key = (BACKUP_SSH_KEY or "").replace("\\n", "\n")
    if not key or os.name == "nt":
        return False
    ssh_dir = Path("/root/.ssh")
    ssh_dir.mkdir(parents=True, exist_ok=True)
    key_file = ssh_dir / "id_ed25519"
    key_file.write_text(key if key.endswith("\n") else key + "\n", encoding="utf-8")
    key_file.chmod(0o600)
    os.environ["GIT_SSH_COMMAND"] = "ssh -o StrictHostKeyChecking=accept-new"
    return True


def _push(package: Path) -> str:
    from git import Repo

    REPO_DIR.mkdir(parents=True, exist_ok=True)
    if not (REPO_DIR / ".git").exists():
        if not BACKUP_REPO:
            raise RuntimeError("BACKUP_REPO 未配置")
        Repo.clone_from(BACKUP_REPO, REPO_DIR)
    shutil.copy2(package, REPO_DIR / package.name)
    repo = Repo(REPO_DIR)
    repo.git.add(A=True)
    repo.index.commit(f"backup: {datetime.now():%Y-%m-%d %H:%M:%S}")
    if repo.remotes:
        repo.remote().push()
    return repo.head.commit.hexsha[:8]


def _save_status(status: dict) -> None:
    try:
        store.db["backup_status"].replace_one({"_id": "last"}, {"_id": "last", **status}, upsert=True)
    except Exception:
        pass


def last_status() -> dict:
    try:
        doc = store.db["backup_status"].find_one({"_id": "last"}) or {}
        doc.pop("_id", None)
        return doc
    except Exception:
        return {}


def run_backup() -> dict:
    started = datetime.now()
    files = collect() + export_artifacts()
    hits = scan_files(files)

    if hits:
        alert_log = LOG_DIR / "backup-alert.log"
        with open(alert_log, "a", encoding="utf-8") as fh:
            fh.write(f"{started:%Y-%m-%d %H:%M:%S} blocked hits={hits}\n")
        status = {"status": "blocked", "hits": len(hits), "detail": hits[:5],
                  "at": started.isoformat(timespec="seconds")}
        _save_status(status)
        shutil.rmtree(STAGING, ignore_errors=True)
        return status

    package = make_tar(files)
    base = {"package": package.name, "size": package.stat().st_size,
            "files": len(files), "at": started.isoformat(timespec="seconds"),
            "dry_run": BACKUP_DRY_RUN}

    if BACKUP_DRY_RUN or not init_ssh():
        status = {"status": "dry_run", **base}
    else:
        try:
            status = {"status": "pushed", "commit": _push(package), **base}
        except Exception as exc:
            status = {"status": "push_failed", "error": str(exc), **base}

    _save_status(status)
    shutil.rmtree(STAGING, ignore_errors=True)
    return status
