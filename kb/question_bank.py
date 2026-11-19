"""题库自动生成：从图谱关系生成问句与标准答案，作为回归验证集。"""
from datetime import datetime

from pymongo import MongoClient, UpdateOne

import config
from clean import split_prevent
from schema import (
    INTENT_ASK_CHECK, INTENT_ASK_DRUG, INTENT_ASK_PREVENT, INTENT_ASK_SYMPTOM,
)

QUERY_SPECS = [
    (INTENT_ASK_DRUG, "HAS_DRUG", "drug", "{d}吃什么药", "{d}的常用药物"),
    (INTENT_ASK_SYMPTOM, "HAS_SYMPTOM", "symptom", "{d}有哪些症状", "{d}的常见症状"),
    (INTENT_ASK_CHECK, "NEED_CHECK", "check", "{d}需要做什么检查", "{d}的相关检查"),
    (INTENT_ASK_PREVENT, "PREVENTS", "prevent", "{d}怎么预防", "{d}的预防措施"),
]

BATCH = 1000


def _col():
    client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)
    return client, client[config.MONGO_DB]["question_bank"]


def clear() -> int:
    """清空题库：图谱重建后，旧题（含已过滤脏值的关系）不应残留。"""
    client, col = _col()
    try:
        return col.delete_many({}).deleted_count
    finally:
        client.close()


def save_questions(items: list) -> int:
    """批量 upsert，数万条题库也只需数十次往返。"""
    if not items:
        return 0
    # 同一 qid 可能同时来自关系与属性，后写入者覆盖
    items = list({item["qid"]: item for item in items}.values())
    client, col = _col()
    created = 0
    now = datetime.now().isoformat(timespec="seconds")
    try:
        col.create_index([("qid", 1)], unique=True)
        for i in range(0, len(items), BATCH):
            ops = [
                UpdateOne({"qid": item["qid"]}, {"$set": {**item, "created_at": item.get("created_at", now)}}, upsert=True)
                for item in items[i:i + BATCH]
            ]
            created += col.bulk_write(ops, ordered=False).upserted_count
    finally:
        client.close()
    return created


def _make(disease: str, intent: str, values: list, template: str, answer_subject: str) -> dict:
    question = template.format(d=disease)
    return {
        "qid": f"{intent}:{disease}",
        "question": question,
        "intent": intent,
        "entity": disease,
        "expected": sorted(values),
        "answer_hint": f"{answer_subject}包括：" + "、".join(values),
        "source": "graph",
    }


def generate_for_record(record: dict) -> int:
    """单条 clean record 生成 4 类问句，供自动入库后立即回归。"""
    disease = (record.get("name") or "").split("（")[0].split("(")[0].strip()
    if not disease:
        return 0
    items = []
    for intent, _rel, field, template, subject in QUERY_SPECS:
        values = [str(v).strip() for v in (record.get(field) or []) if str(v).strip()]
        if values:
            items.append(_make(disease, intent, values, template, subject.format(d=disease)))
    return save_questions(items)


def generate_from_graph() -> int:
    """遍历 HAS_DRUG / HAS_SYMPTOM / NEED_CHECK / PREVENTS 关系生成题库。"""
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(config.NEO4J_URI, auth=(config.NEO4J_USER, config.NEO4J_PASSWORD))
    items = []
    try:
        with driver.session() as session:
            for intent, rel, field, template, subject in QUERY_SPECS:
                rows = session.run(
                    f"MATCH (d:Disease)-[:{rel}]->(m) WHERE m.name IS NOT NULL AND trim(m.name) <> '' "
                    "RETURN d.name AS disease, collect(DISTINCT m.name) AS values"
                ).data()
                for row in rows:
                    disease = (row["disease"] or "").strip()
                    values = [v for v in row["values"] if v]
                    if disease and values:
                        items.append(_make(disease, intent, values, template, subject.format(d=disease)))
            # 结构化数据的预防措施是长文本属性，不建 Prevent 节点，按切分结果生成问句
            rows = session.run(
                "MATCH (d:Disease) WHERE d.prevent_text IS NOT NULL AND trim(d.prevent_text) <> '' "
                "RETURN d.name AS disease, d.prevent_text AS text"
            ).data()
            for row in rows:
                disease = (row["disease"] or "").strip()
                values = split_prevent(row["text"])
                if disease and values:
                    items.append(_make(disease, INTENT_ASK_PREVENT, values, "{d}怎么预防", f"{disease}的预防措施"))
    finally:
        driver.close()
    save_questions(items)
    return len(items)


def load_questions(limit: int = 0) -> list:
    client, col = _col()
    try:
        cursor = col.find({}, {"_id": 0}).sort("qid", 1)
        if limit:
            cursor = cursor.limit(limit)
        return list(cursor)
    finally:
        client.close()


def count() -> int:
    client, col = _col()
    try:
        return col.count_documents({})
    finally:
        client.close()
