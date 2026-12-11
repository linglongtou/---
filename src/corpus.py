"""已采集问答语料：Huatuo26M-Lite 10,000 条的导入、统计与读取。

数据来自根目录 `医药问答数据集_10000条.jsonl`（构建脚本见工作区根 `构建医药问答数据集.py`），
已复制到 `data/corpus_qa/`。本模块只做幂等入库与统计，不参与答案生成。
"""
import hashlib
import json
import logging
from datetime import datetime

from pymongo import MongoClient

import config

logger = logging.getLogger("corpus")
COLLECTION = "qa_corpus"


def iter_records(path=None):
    """逐行读取 JSONL，补 doc_id 与溯源字段。"""
    path = path or config.QA_CORPUS_PATH
    if not path.exists():
        return
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            question = (obj.get("question") or "").strip()
            answer = (obj.get("answer") or "").strip()
            if not question or not answer:
                continue
            yield {
                "doc_id": hashlib.sha256(f"{question}\n{answer}".encode("utf-8")).hexdigest()[:32],
                "department": (obj.get("department") or "未标注").strip(),
                "question": question,
                "answer": answer,
                "related_diseases": (obj.get("related_diseases") or "").strip(),
                "quality_score": obj.get("quality_score") or 0,
                "source_dataset": obj.get("source_dataset") or "Huatuo26M-Lite (FreedomIntelligence)",
                "source_url": obj.get("source_url") or "",
                "license": obj.get("license") or "Apache-2.0",
            }


def _col():
    client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)
    return client, client[config.MONGO_DB][COLLECTION]


def count() -> int:
    client, col = _col()
    try:
        return col.count_documents({})
    finally:
        client.close()


def import_corpus(force: bool = False) -> dict:
    """幂等导入：按 doc_id upsert，重复执行数量不增；返回统计并写日志。"""
    path = config.QA_CORPUS_PATH
    if not path.exists():
        return {"skipped": True, "reason": f"missing {path.name}"}
    client, col = _col()
    inserted = existed = 0
    try:
        col.create_index([("doc_id", 1)], unique=True)
        col.create_index([("department", 1)])
        for doc in iter_records(path):
            res = col.update_one({"doc_id": doc["doc_id"]}, {"$set": doc}, upsert=True)
            if res.upserted_id is not None:
                inserted += 1
            else:
                existed += 1
        result = {"inserted": inserted, "existed": existed, "total": col.count_documents({}), "file": path.name}
    finally:
        client.close()
    logger.info("corpus import: %s", result)
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    with (config.LOG_DIR / "import_corpus.log").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), **result}, ensure_ascii=False) + "\n")
    return result


def all_questions(limit: int = 10000) -> list:
    """全量问句（意图模型训练用，不需要疾病名出现在问句中）。"""
    client, col = _col()
    try:
        cursor = col.find({}, {"_id": 0, "question": 1}).limit(limit)
        return [row["question"] for row in cursor]
    finally:
        client.close()


def stats() -> dict:
    """语料库概览：总数、科室分布、已知疾病命中数。"""
    client, col = _col()
    try:
        rows = list(col.aggregate([
            {"$group": {"_id": "$department", "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
            {"$limit": 10},
        ]))
        diseases = {}
        for name in ("感冒", "风热感冒", "高血压", "糖尿病", "急性咽炎", "慢性胃炎", "急性支气管炎"):
            diseases[name] = col.count_documents({"related_diseases": {"$regex": name}})
        return {
            "total": col.count_documents({}),
            "departments": [{"name": r["_id"], "count": r["count"]} for r in rows],
            "related_disease_counts": diseases,
            "source": "Huatuo26M-Lite (FreedomIntelligence) / Apache-2.0",
        }
    finally:
        client.close()
