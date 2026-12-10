"""ICD-10 中文病名导入：只建 Disease 节点，source=ICD-10，不造关系。

数据源：gitee.com/binlily/icd10-dictionary-crawler 的 icd-10.csv（Apache-2.0），
每行格式为 [中文病名, ICD 编码, 拼音缩写]。
幂等：同名节点 MERGE；姓名在任意标签已存在则跳过，避免与症状/药物实体冲突。
"""
import csv
import json
import logging
import re
import sys

from neo4j import GraphDatabase
from pymongo import MongoClient, UpdateOne

import config
from link_isolated import chapter_of, load_categories

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
logger = logging.getLogger("icd10")

SOURCE = "ICD-10"
SOURCE_URL = "https://gitee.com/binlily/icd10-dictionary-crawler（ICD-10 中文病名表，Apache-2.0）"
CSV_PATH = config.BASE_DIR / "data" / "icd10" / "icd-10.csv"
URL_PREFIX = "icd10://"
BATCH = 1000

# 只收纯中文 2-20 字；带括号/标点的别名不下沉为独立疾病节点
VALID = re.compile(r"^[\u4e00-\u9fff]{2,20}$")
# 非疾病实体后缀，避免把检查/手术类条目当疾病
BAD_SUFFIX = ("检查", "化验", "整形", "手术", "治疗", "预防", "疫苗", "保健", "用药")


def clean_name(name: str) -> str:
    name = (name or "").strip()
    if not VALID.match(name) or name.endswith(BAD_SUFFIX):
        return ""
    return name


def load_icd(path=CSV_PATH) -> dict:
    """返回 {病名: ICD 编码}，同名保留首次出现的编码。"""
    items = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 2:
                continue
            name, code = clean_name(row[0]), row[1].strip()
            if name and code and name not in items:
                items[name] = code
    return items


def graph_names(driver) -> set:
    with driver.session() as session:
        return {r["name"] for r in session.run("MATCH (n) WHERE n.name IS NOT NULL RETURN DISTINCT n.name AS name")}


def merge_nodes(driver, rows: list) -> int:
    # 同时补齐 ICD 分类边：新建的 ICD 病名立刻有归属，不会留下孤立节点
    cypher = """
    UNWIND $rows AS row
    MERGE (d:Disease {name: row.name})
    ON CREATE SET d.created_at = timestamp()
    SET d.source = row.source, d.source_url = row.source_url,
        d.icd10 = row.code, d.extracted = true, d.updated_at = timestamp()
    MERGE (c:IcdCategory {code: row.cat})
    ON CREATE SET c.name = row.cat_name, c.chapter = row.chapter,
                  c.chapter_name = row.chapter_name, c.created_at = timestamp()
    MERGE (d)-[r:CLASSIFIED_AS]->(c) ON CREATE SET r.source = 'ICD-10'
    """
    with driver.session() as session:
        for start in range(0, len(rows), BATCH):
            session.run(cypher, rows=rows[start:start + BATCH]).consume()
    return len(rows)


def upsert_mongo(rows: list) -> int:
    client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)
    try:
        col = client[config.MONGO_DB]["clean_disease"]
        ops = [
            UpdateOne({"url": f"{URL_PREFIX}{row['name']}"}, {"$set": {
                "url": f"{URL_PREFIX}{row['name']}",
                "name": row["name"],
                "desc": "",
                "symptom": [], "drug": [], "check": [], "prevent": [], "cure_way": [],
                "prevent_text": "",
                "department": "", "category": "",
                "icd10": row["code"],
                "source": SOURCE, "source_url": SOURCE_URL,
            }}, upsert=True)
            for row in rows
        ]
        for start in range(0, len(ops), BATCH):
            col.bulk_write(ops[start:start + BATCH], ordered=False)
        return col.count_documents({"source": SOURCE})
    finally:
        client.close()


def stats(driver) -> dict:
    with driver.session() as session:
        total = session.run("MATCH (d:Disease) RETURN count(d) AS c").single()["c"]
        icd = session.run("MATCH (d:Disease {source: 'ICD-10'}) RETURN count(d) AS c").single()["c"]
    return {"disease_nodes": total, "icd10_nodes": icd}


def main() -> dict:
    items = load_icd()
    driver = GraphDatabase.driver(config.NEO4J_URI, auth=(config.NEO4J_USER, config.NEO4J_PASSWORD))
    try:
        existing = graph_names(driver)
        categories = load_categories(CSV_PATH)
        new_rows = []
        for name, code in sorted(items.items()):
            if name in existing:
                continue
            roman, title = chapter_of(code)
            cat = code[:3]
            new_rows.append({"name": name, "code": code, "source": SOURCE, "source_url": SOURCE_URL,
                             "cat": cat, "cat_name": categories.get(cat, cat),
                             "chapter": roman, "chapter_name": title})
        logger.info("ICD-10 病名 %s 个，图谱已有 %s 个，可补 %s 个",
                    len(items), len(items) - len(new_rows), len(new_rows))
        if not new_rows:
            return {"added": 0, "mongo": 0, **stats(driver)}
        added = merge_nodes(driver, new_rows)
        mongo_total = upsert_mongo(new_rows)
        result = {"added": added, "mongo": mongo_total, **stats(driver)}
        logger.info("ICD-10 入图完成 %s", result)
        return result
    finally:
        driver.close()


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2))
    sys.exit(0)
