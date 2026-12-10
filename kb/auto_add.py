"""知识库 / 题库自动添加：目录监听 + 接口触发 + 定时同步，三条路径共用同一条流水线。"""
import hashlib
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path

from pymongo import MongoClient

import config
from build_graph import write_triples
from clean import clean_record
from extract import extract_triples
from parser import parse_disease_page
from kb import question_bank

logger = logging.getLogger("kb.auto_add")

SUPPORTED = {".md", ".txt", ".html", ".htm", ".pdf", ".json"}
_SECTION_RE = re.compile(r"(症状|用药|药物|检查|预防|治疗)\s*[:：]\s*(.*)")


def _client():
    return MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)


def _log(stats: dict):
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    line = {"time": datetime.now().isoformat(timespec="seconds"), **stats}
    with (config.LOG_DIR / "kb-sync.log").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def iter_files(root: Path):
    for path in sorted(Path(root).rglob("*")):
        if path.is_file() and path.suffix.lower() in SUPPORTED:
            yield path


def doc_id_of(path: Path) -> str:
    """幂等键：相对路径 + 内容哈希，文件未变则不会重复入库。"""
    rel = path.relative_to(config.BASE_DIR).as_posix() if path.is_relative_to(config.BASE_DIR) else str(path)
    return hashlib.sha256((rel + path.read_bytes().decode("utf-8", "ignore")).encode("utf-8")).hexdigest()


def parse_text_document(text: str, name: str = "") -> dict:
    """轻量 Markdown / 文本解析：优先取二级标题作为疾病名，按关键词分段。"""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    record = {"name": "", "desc": "", "symptom": [], "drug": [], "check": [], "prevent": []}
    disease = name
    if not disease:
        headings = [ln for ln in lines if ln.startswith("#")]
        level2 = [h for h in headings if h.startswith("## ")]
        if level2 or headings:
            disease = (level2 or headings)[0].lstrip("#").strip()
    for line in lines:
        if line.startswith("#"):
            continue
        match = _SECTION_RE.search(line)
        if match:
            key = {"用药": "drug", "药物": "drug", "症状": "symptom", "检查": "check", "预防": "prevent"}.get(match.group(1))
            if key:
                record[key].append(match.group(2))
                continue
        if not record["desc"]:
            record["desc"] = line
    if not disease:
        for line in lines:
            if len(line) <= 20 and "：" not in line and ":" not in line:
                disease = line
                break
    record["name"] = disease or name
    for field in ("symptom", "drug", "check", "prevent"):
        record[field] = "、".join(record[field])
    return record


def read_record(path: Path) -> dict:
    suffix = path.suffix.lower()
    raw = path.read_text(encoding="utf-8", errors="ignore")
    if suffix in {".html", ".htm", ".json"}:
        return parse_disease_page(raw, url=f"file://{path.name}", source="inbox")
    return parse_text_document(raw)


def parse_and_clean(path: Path) -> dict:
    record = clean_record(read_record(path))
    record["doc_id"] = doc_id_of(path)
    record["ingested_at"] = datetime.now().isoformat(timespec="seconds")
    return record


def sync_once(inbox=None) -> dict:
    inbox = Path(inbox or config.INBOX_DIR)
    stats = {"scanned": 0, "added": 0, "skipped": 0, "questions": 0, "failed": 0, "duration_ms": 0}
    started = time.time()
    client = _client()
    try:
        db = client[config.MONGO_DB]
        raw_col, clean_col = db["raw_kb"], db["clean_kb"]
        index_col, pending_col = db["kb_index"], db["kb_pending"]
        for path in iter_files(inbox):
            stats["scanned"] += 1
            try:
                doc_id = doc_id_of(path)
                if index_col.find_one({"doc_id": doc_id}):
                    stats["skipped"] += 1
                    continue
                record = parse_and_clean(path)
                if not record.get("name"):
                    stats["failed"] += 1
                    logger.warning("no disease name: %s", path.name)
                    continue
                triples = extract_triples(record)
                raw_col.update_one({"doc_id": doc_id}, {"$set": {**record, "raw": path.read_text(encoding="utf-8", errors="ignore")}}, upsert=True)
                clean_col.update_one({"doc_id": doc_id}, {"$set": record}, upsert=True)
                if config.KB_REQUIRE_REVIEW:
                    pending_col.update_one({"doc_id": doc_id}, {"$set": {"record": record, "triples": triples, "status": "pending"}}, upsert=True)
                    index_col.update_one({"doc_id": doc_id}, {"$set": {"status": "pending", "path": path.name}}, upsert=True)
                    stats["skipped"] += 1
                    continue
                write_triples(triples, desc_map={record["name"]: record.get("desc", "")})
                stats["questions"] += question_bank.generate_for_record(record)
                stats["added"] += 1
                index_col.update_one({"doc_id": doc_id}, {"$set": {"status": "done", "path": path.name, "at": record["ingested_at"]}}, upsert=True)
            except Exception as exc:
                stats["failed"] += 1
                logger.exception("sync failed %s: %s", path.name, exc)
        stats["duration_ms"] = int((time.time() - started) * 1000)
        db["kb_stats"].insert_one({"time": datetime.now().isoformat(timespec="seconds"), **stats})
    finally:
        client.close()
    if stats["added"]:
        # 有新知识入库后重建词典，保证新实体能被在线问答识别
        try:
            import build_assets

            build_assets.build(force=True)
        except Exception as exc:
            logger.warning("rebuild assets failed: %s", exc)
    # 入库可能改动 Disease 节点关系，收尾补一次孤立节点（ICD 分类 + 问答共现）
    try:
        from link_isolated import link_all

        stats["isolated_after"] = link_all()["after"]["isolated"]
    except Exception as exc:
        logger.warning("link isolated failed: %s", exc)
    _log(stats)
    return stats


def approve(doc_id: str) -> bool:
    """审核开关打开后，确认单条待审记录入图。"""
    client = _client()
    try:
        db = client[config.MONGO_DB]
        item = db["kb_pending"].find_one({"doc_id": doc_id})
        if not item:
            return False
        write_triples(item["triples"], desc_map={item["record"]["name"]: item["record"].get("desc", "")})
        question_bank.generate_for_record(item["record"])
        db["kb_pending"].update_one({"doc_id": doc_id}, {"$set": {"status": "approved"}})
        db["kb_index"].update_one({"doc_id": doc_id}, {"$set": {"status": "done"}}, upsert=True)
        return True
    finally:
        client.close()


def latest_stats() -> dict:
    client = _client()
    try:
        db = client[config.MONGO_DB]
        last = db["kb_stats"].find_one({}, {"_id": 0}, sort=[("time", -1)]) or {}
        return {
            "scanned": last.get("scanned", 0),
            "added": last.get("added", 0),
            "skipped": last.get("skipped", 0),
            "questions": question_bank.count(),
            "failed": last.get("failed", 0),
            "duration_ms": last.get("duration_ms", 0),
            "last_run": last.get("time", ""),
            "require_review": config.KB_REQUIRE_REVIEW,
            "pending": db["kb_pending"].count_documents({"status": "pending"}),
        }
    finally:
        client.close()


def start_background():
    """目录监听 + 定时同步，任一失败不影响主服务。"""
    tasks = {}
    try:
        from watchdog.observers import Observer
        from watchdog.events import FileSystemEventHandler

        class Handler(FileSystemEventHandler):
            def on_created(self, event):
                if not event.is_directory and Path(event.src_path).suffix.lower() in SUPPORTED:
                    time.sleep(1)
                    sync_once()

        if config.KB_ENABLE_WATCHDOG:
            observer = Observer()
            observer.schedule(Handler(), str(config.INBOX_DIR), recursive=False)
            observer.start()
            tasks["watchdog"] = observer
    except Exception as exc:
        logger.warning("watchdog unavailable: %s", exc)

    try:
        from apscheduler.schedulers.background import BackgroundScheduler

        scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
        scheduler.add_job(sync_once, "interval", minutes=config.KB_SYNC_INTERVAL_MIN, id="kb_sync")
        scheduler.start()
        tasks["scheduler"] = scheduler
    except Exception as exc:
        logger.warning("scheduler unavailable: %s", exc)
    return tasks
