"""知识库自动入库：内容哈希判变更、本地 0.6B 批量编码、幂等 upsert。"""
import hashlib
import time
from datetime import datetime
from pathlib import Path

from config import INBOX_DIR, KB_REQUIRE_REVIEW, LOG_DIR
from rag import ingest, store

_LOGGER_FILE = LOG_DIR / "kb-sync.log"


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _log(line: str) -> None:
    with open(_LOGGER_FILE, "a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {line}\n")


def iter_changed_files(inbox: Path = INBOX_DIR) -> list[tuple[Path, str]]:
    """按内容哈希只挑新增或修改过的文件，避免每次全量重算。"""
    inbox = Path(inbox)
    if not inbox.exists():
        return []
    changed: list[tuple[Path, str]] = []
    for path in sorted(inbox.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in ingest.SUPPORTED:
            continue
        digest = _file_hash(path)
        rec = store.db["kb_files"].find_one({"_id": str(path)})
        if rec and rec.get("hash") == digest:
            continue
        changed.append((path, digest))
    return changed


def sync_once(inbox: Path = INBOX_DIR) -> dict:
    """同步一次：扫描 → 去重 → 切块 → 编码 → upsert → 记录状态。"""
    t0 = time.perf_counter()
    changed = iter_changed_files(inbox)

    if KB_REQUIRE_REVIEW and changed:
        # 审核模式：新块先落 kb_pending，人工确认后才入向量库
        pending = []
        for path, _ in changed:
            for chunk in ingest.split_and_tag(path):
                if not store.exists(chunk["chunk_id"]):
                    pending.append({k: v for k, v in chunk.items() if k != "dense"})
        if pending:
            store.db["kb_pending"].insert_many(pending)
        stats = {"scanned": len(changed), "chunks": len(pending), "added": 0,
                 "skipped": 0, "embed_ms": 0.0, "pending": len(pending),
                 "total_chunks": store.count_points()}
    else:
        stats = ingest.ingest_paths([p for p, _ in changed])
        stats["changed_files"] = len(changed)
        # 药品说明书不在 corpus 目录，单独增量入库，保证一次同步覆盖三类语料
        labels = ingest.ingest_labels()
        for key in ("chunks", "added", "skipped", "embed_ms"):
            stats[key] = round(stats.get(key, 0) + labels.get(key, 0), 2)
        stats["total_chunks"] = store.count_points()

    stats["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    stats["synced_at"] = datetime.now().isoformat(timespec="seconds")
    for path, digest in changed:
        store.db["kb_files"].replace_one(
            {"_id": str(path)},
            {"_id": str(path), "hash": digest, "synced_at": stats["synced_at"]},
            upsert=True,
        )
    store.save_kb_state(stats)
    _log(f"added={stats.get('added', 0)} skipped={stats.get('skipped', 0)} "
         f"chunks={stats.get('total_chunks', 0)} embed_ms={stats.get('embed_ms', 0)}")
    return stats


def last_kb_stats() -> dict:
    state = store.load_kb_state()
    state.setdefault("total_chunks", store.count_points())
    return state
