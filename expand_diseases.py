"""从本地问答数据集补齐疾病节点（只建 Disease 节点，不造关系）。

数据源：医药问答数据集_10000条_结构化.jsonl 的 matched_disease / related_diseases。
流程：清洗过滤 -> 排除图谱已有实体 -> 幂等写 Mongo clean_disease -> UNWIND MERGE 入 Neo4j。
重复执行不会重复建点（name 唯一约束 + MERGE）。
"""
import json
import logging
import re
import sys

from neo4j import GraphDatabase
from pymongo import MongoClient, UpdateOne

import config

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
logger = logging.getLogger("expand")

SOURCE = "医药问答数据集疾病名（本地抽取）"
SOURCE_URL = "本地文件：医药问答数据集_10000条_结构化.jsonl"
URL_PREFIX = "qaext://"
BATCH = 1000

# 疾病名白名单：2-20 个字符，仅中文/字母/数字，且至少含一个汉字。
# 纯英文碎片（al/hiv）、含标点、含空格、超长文本一律丢弃。
VALID = re.compile(r"^(?=.*[\u4e00-\u9fff])[\u4e00-\u9fffA-Za-z0-9]{2,20}$")
# 明显不是疾病名的后缀（检查项、手术/整形、防治动作），避免语义污染
BAD_SUFFIX = ("检查", "化验", "整形", "手术", "治疗", "预防", "疫苗", "保健", "用药", "吃什么药")


def clean_name(name: str) -> str:
    name = (name or "").strip()
    if not VALID.match(name):
        return ""
    if name.endswith(BAD_SUFFIX):
        return ""
    return name


def local_candidates() -> set:
    """从问答数据集的疾病字段抽取候选病名。"""
    names = set()
    path = config.BASE_DIR.parent / "医药问答数据集_10000条_结构化.jsonl"
    if not path.exists():
        path = config.BASE_DIR / "data" / "qa_structured.jsonl"
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            for key in ("matched_disease", "related_diseases"):
                value = obj.get(key)
                for item in value if isinstance(value, list) else [value]:
                    if isinstance(item, str):
                        name = clean_name(item)
                        if name:
                            names.add(name)
    return names


def graph_names(driver) -> set:
    """图谱中任意标签已存在的名字，避免同名实体被建成第二个 Disease 节点。"""
    with driver.session() as session:
        rows = session.run("MATCH (n) WHERE n.name IS NOT NULL RETURN DISTINCT n.name AS name")
        return {r["name"] for r in rows}


def merge_nodes(driver, names: list) -> int:
    cypher = """
    UNWIND $rows AS row
    MERGE (d:Disease {name: row.name})
    ON CREATE SET d.created_at = timestamp()
    SET d.source = row.source, d.source_url = row.source_url,
        d.extracted = true, d.updated_at = timestamp()
    """
    rows = [{"name": n, "source": SOURCE, "source_url": SOURCE_URL} for n in names]
    with driver.session() as session:
        for start in range(0, len(rows), BATCH):
            session.run(cypher, rows=rows[start:start + BATCH]).consume()
    return len(rows)


def upsert_mongo(names: list) -> int:
    """幂等落库，保证 build_from_clean 全量重建时新节点不会丢。"""
    client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)
    try:
        col = client[config.MONGO_DB]["clean_disease"]
        ops = [
            UpdateOne({"url": f"{URL_PREFIX}{name}"}, {"$set": {
                "url": f"{URL_PREFIX}{name}",
                "name": name,
                "desc": "",
                "symptom": [], "drug": [], "check": [], "prevent": [], "cure_way": [],
                "prevent_text": "",
                "department": "", "category": "",
                "source": SOURCE, "source_url": SOURCE_URL,
            }}, upsert=True)
            for name in names
        ]
        for start in range(0, len(ops), BATCH):
            col.bulk_write(ops[start:start + BATCH], ordered=False)
        return col.count_documents({"source": SOURCE})
    finally:
        client.close()


def stats(driver) -> dict:
    with driver.session() as session:
        total = session.run("MATCH (d:Disease) RETURN count(d) AS c").single()["c"]
        extracted = session.run("MATCH (d:Disease {extracted: true}) RETURN count(d) AS c").single()["c"]
    return {"disease_nodes": total, "extracted_nodes": extracted}


def main() -> dict:
    candidates = local_candidates()
    driver = GraphDatabase.driver(config.NEO4J_URI, auth=(config.NEO4J_USER, config.NEO4J_PASSWORD))
    try:
        existing = graph_names(driver)
        new_names = sorted(candidates - existing)
        logger.info("候选病名 %s 个，图谱已有 %s 个，可补 %s 个", len(candidates), len(candidates & existing), len(new_names))
        if not new_names:
            return {"added": 0, "mongo": 0, **stats(driver)}
        added = merge_nodes(driver, new_names)
        mongo_total = upsert_mongo(new_names)
        result = {"added": added, "mongo": mongo_total, **stats(driver), "names": new_names}
        logger.info("入图完成 %s", {k: v for k, v in result.items() if k != "names"})
        return result
    finally:
        driver.close()


if __name__ == "__main__":
    print(json.dumps({k: v for k, v in main().items() if k != "names"}, ensure_ascii=False, indent=2))
    sys.exit(0)
