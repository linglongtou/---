"""结构化疾病数据导入：39 疾病百科（liuhuanyong/QASystemOnMedicalKG 整理）。

原始字段 symptom / drug / check 直接对应图谱关系；prevent 是长文本，
存为 Disease 节点属性 prevent_text，不建成 Prevent 实体，避免长句污染词典。
"""
import hashlib
import json
import logging
import re
from pathlib import Path

from pymongo import MongoClient, UpdateOne

import config
from clean import clean_text, normalize_list

logger = logging.getLogger("structured")

# 源数据夹杂罗马数字编号（Ⅰ/Ⅱ）、纯符号等碎片，只保留含中文或英文字母的条目
_TEXT_RE = re.compile(r"[\u4e00-\u9fffA-Za-z]")

SOURCE = "39疾病百科（liuhuanyong/QASystemOnMedicalKG 整理）"
SOURCE_URL = "https://github.com/liuhuanyong/QASystemOnMedicalKG"
PREVENT_MAX = 600
VALUE_MAX = 30
BATCH = 1000


def _values(items) -> list:
    """列表标准化 + 丢弃超长/空值/纯编号碎片，保持原始顺序。"""
    out = []
    for item in normalize_list(items):
        if not item or len(item) > VALUE_MAX or not _TEXT_RE.search(item):
            continue
        if item not in out:
            out.append(item)
    return out


def iter_records(path=None):
    """逐行读取原始 JSONL，产出 {"raw": 原始对象, "clean": 清洗后记录}。"""
    path = Path(path or config.STRUCTURED_KG_PATH)
    if not path.exists():
        logger.warning("结构化数据集不存在: %s", path)
        return
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            name = clean_text(obj.get("name"))
            if not name:
                continue
            url = f"structured://{name}"
            category = clean_text(obj.get("category"))
            parts = [p.strip() for p in category.split("|") if p.strip()]
            clean = {
                "name": name,
                "desc": clean_text(obj.get("desc")),
                "symptom": _values(obj.get("symptom")),
                "drug": _values(obj.get("drug")),
                "check": _values(obj.get("check")),
                # 预防措施为长文本，走节点属性而不是实体关系
                "prevent": [],
                "prevent_text": clean_text(obj.get("prevent"))[:PREVENT_MAX],
                "cure_way": _values(obj.get("cure_way")),
                "cure_lasttime": clean_text(obj.get("cure_lasttime")),
                "department": parts[1] if len(parts) > 1 else "",
                "category": category,
                "source": SOURCE,
                "source_url": SOURCE_URL,
                "url": url,
                "doc_id": hashlib.sha256(name.encode("utf-8")).hexdigest()[:32],
            }
            yield {"raw": {"url": url, "name": name, "source": SOURCE, "source_url": SOURCE_URL, "raw": obj},
                   "clean": clean}


def _client():
    return MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)


def count() -> int:
    client = _client()
    try:
        return client[config.MONGO_DB]["clean_disease"].count_documents({"source": SOURCE})
    finally:
        client.close()


def import_structured(path=None) -> dict:
    """幂等导入：url 为唯一键，重复执行只更新不新增。"""
    client = _client()
    stats = {"total": 0, "inserted": 0, "updated": 0}
    raw_ops, clean_ops = [], []
    try:
        db = client[config.MONGO_DB]
        raw_col, clean_col = db["raw_disease"], db["clean_disease"]

        def flush():
            if not raw_ops:
                return
            raw_col.bulk_write(raw_ops, ordered=False)
            clean_res = clean_col.bulk_write(clean_ops, ordered=False)
            stats["inserted"] += clean_res.upserted_count
            stats["updated"] += clean_res.matched_count
            raw_ops.clear()
            clean_ops.clear()

        for item in iter_records(path):
            stats["total"] += 1
            raw_ops.append(UpdateOne({"url": item["raw"]["url"]}, {"$set": item["raw"]}, upsert=True))
            clean_ops.append(UpdateOne({"url": item["clean"]["url"]}, {"$set": item["clean"]}, upsert=True))
            if len(clean_ops) >= BATCH:
                flush()
        flush()
    finally:
        client.close()
    logger.info("structured import %s", stats)
    return stats


def stats() -> dict:
    """供 /health 与页面展示的来源统计。"""
    client = _client()
    try:
        col = client[config.MONGO_DB]["clean_disease"]
        total = col.count_documents({"source": SOURCE})
        with_symptom = col.count_documents({"source": SOURCE, "symptom.0": {"$exists": True}})
        with_drug = col.count_documents({"source": SOURCE, "drug.0": {"$exists": True}})
        with_check = col.count_documents({"source": SOURCE, "check.0": {"$exists": True}})
    finally:
        client.close()
    return {"total": total, "with_symptom": with_symptom, "with_drug": with_drug, "with_check": with_check}
