"""启动引导：等待数据库 -> 采集语料 -> 清洗入库 -> 建图 -> 题库 -> 训练（缺模型时）。"""
import json
import logging
import sys
import time
from datetime import datetime

from pymongo import MongoClient, ASCENDING, DESCENDING
from neo4j import GraphDatabase

import config
from build_graph import build_from_clean, graph_stats, write_triples
from build_assets import build as build_assets
from clean import clean_record
from corpus import count as corpus_count, import_corpus
from crawler import collect_sources, save_raw
from extract import extract_triples
from kb import question_bank
from parser import parse_disease_page
from structured import count as structured_count, import_structured

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("bootstrap")


def wait_for_services(timeout: int = 120) -> bool:
    deadline = time.time() + timeout
    mongo_ok = neo4j_ok = False
    while time.time() < deadline:
        try:
            MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=2000).admin.command("ping")
            mongo_ok = True
        except Exception:
            mongo_ok = False
        try:
            driver = GraphDatabase.driver(config.NEO4J_URI, auth=(config.NEO4J_USER, config.NEO4J_PASSWORD))
            with driver.session() as session:
                session.run("RETURN 1").consume()
            driver.close()
            neo4j_ok = True
        except Exception:
            neo4j_ok = False
        if mongo_ok and neo4j_ok:
            return True
        time.sleep(3)
    logger.error("services not ready mongo=%s neo4j=%s", mongo_ok, neo4j_ok)
    return False


def init_collections():
    client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)
    db = client[config.MONGO_DB]
    for name in ("raw_disease", "clean_disease", "qa_logs", "question_bank", "kb_index", "kb_pending", "kb_stats", "kb_raw", "clean_kb", "raw_kb", "qa_corpus"):
        db.create_collection(name) if name not in db.list_collection_names() else None
    db["raw_disease"].create_index([("url", ASCENDING)], unique=True)
    db["clean_disease"].create_index([("name", ASCENDING)])
    db["qa_logs"].create_index([("time", DESCENDING)])
    db["question_bank"].create_index([("qid", ASCENDING)], unique=True)
    client.close()


def ingest_corpus() -> int:
    """本地语料 -> 原始集合（永不覆盖）-> 清洗集合 -> 三元组。"""
    docs = collect_sources()
    raw_records, all_triples, clean_docs = [], [], []
    for doc in docs:
        record = parse_disease_page(doc["html"], url=doc["url"], source=doc["source"])
        if not record.get("name"):
            continue
        record["date"] = datetime.now().date().isoformat()
        raw_records.append(record)
        cleaned = clean_record(record)
        clean_docs.append(cleaned)
        all_triples.extend(extract_triples(cleaned))
    raw = save_raw(raw_records)
    client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)
    col = client[config.MONGO_DB]["clean_disease"]
    for record in clean_docs:
        col.update_one({"url": record["url"]}, {"$set": record}, upsert=True)
    client.close()
    logger.info("corpus ingested raw=%s triples=%s", raw, len(all_triples))
    write_triples(all_triples, desc_map={d["name"]: d.get("desc", "") for d in clean_docs})
    return raw


def main() -> dict:
    started = time.time()
    status = {"started_at": datetime.now().isoformat(timespec="seconds"), "steps": []}
    if not wait_for_services():
        status["ok"] = False
        _save(status)
        sys.exit(1)
    init_collections()

    if corpus_count() == 0:
        result = import_corpus()
        status["steps"].append(f"qa_corpus={result.get('total', 0)}")
    else:
        status["steps"].append(f"qa_corpus_exists={corpus_count()}")

    structured_new = 0
    if structured_count() == 0:
        result = import_structured()
        structured_new = result.get("total", 0)
        status["steps"].append(f"structured={structured_new}")
    else:
        status["steps"].append(f"structured_exists={structured_count()}")

    stats = graph_stats()
    if stats["total_nodes"] == 0:
        ingest_corpus()
        status["steps"].append("seed_graph")

    # 图谱疾病数少于结构化数据条数时全量重建（首次导入或数据更新）
    graph_built = stats["nodes"].get("Disease", 0) < structured_count()
    if graph_built:
        built = build_from_clean()
        status["steps"].append(f"graph_build nodes={built['nodes']} rels={built['relations']}")
    else:
        status["steps"].append("graph_exists")

    build_assets(force=structured_new > 0 or graph_built or not config.DICT_PATH.exists())
    status["steps"].append("assets")

    if question_bank.count() == 0 or graph_built:
        if graph_built:
            question_bank.clear()
        question_bank.generate_from_graph()
    status["steps"].append(f"question_bank={question_bank.count()}")

    if graph_built or not (config.MODEL_DIR / "intent_best.pt").exists():
        try:
            import train

            # 词典规模变化后旧模型不再可比，强制以新数据重训并覆盖
            train.main(force=graph_built)
            status["steps"].append("trained")
        except Exception as exc:
            logger.warning("train skipped: %s", exc)
            status["steps"].append("train_skipped")
    else:
        status["steps"].append("model_exists")

    status["graph"] = graph_stats()
    status["ok"] = True
    status["duration_ms"] = int((time.time() - started) * 1000)
    _save(status)
    logger.info("bootstrap done %s", status)
    return status


def _save(status: dict):
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    with (config.LOG_DIR / "bootstrap.json").open("w", encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
