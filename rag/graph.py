"""图谱层：把结构化疾病数据建成 Neo4j 图，并回答由意图驱动的参数化 Cypher 查询。"""
import json
import logging

from neo4j import GraphDatabase

import config

logger = logging.getLogger("rag.graph")

# 意图 -> (关系名, 目标标签, 字段名)；prevent 只存属性，单独处理
INTENT_REL = {
    "ask_drug": ("HAS_DRUG", "Drug"),
    "ask_symptom": ("HAS_SYMPTOM", "Symptom"),
    "ask_check": ("NEED_CHECK", "Check"),
}

_DRIVER = None


def driver():
    """惰性创建驱动，Neo4j 未就绪时由调用方捕获异常走向量兜底。"""
    global _DRIVER
    if _DRIVER is None:
        _DRIVER = GraphDatabase.driver(
            config.NEO4J_URI,
            auth=(config.NEO4J_USER, config.NEO4J_PASSWORD),
            connection_timeout=5,
        )
    return _DRIVER


def split_prevent(text: str) -> list[str]:
    """预防措施是「1、xxx。2、yyy」式长字符串，按编号/换行切成条目。"""
    items, buf = [], ""
    for ch in text or "":
        if ch in "\n":
            if buf.strip():
                items.append(buf.strip())
            buf = ""
            continue
        if ch in "；;":
            if buf.strip():
                items.append(buf.strip())
            buf = ""
            continue
        buf += ch
    if buf.strip():
        items.append(buf.strip())
    return [x.strip("。 ") for x in items if len(x.strip("。 ")) >= 2]


def _text(value) -> str:
    """字段可能是字符串或列表（cure_way 在原数据里是列表），统一压成文本。"""
    if isinstance(value, list):
        return "、".join(str(v).strip() for v in value if str(v).strip())
    return str(value or "").strip()


def _items(value) -> list[str]:
    """症状/药物/检查统一成字符串列表。"""
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [value.strip()] if isinstance(value, str) and value.strip() else []


def load_rows(path=None) -> list[dict]:
    """读取结构化疾病数据，只保留建图需要的字段。"""
    rows = []
    with open(path or config.GRAPH_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            name = _text(item.get("name"))
            if not name:
                continue
            rows.append({
                "name": name,
                "desc": _text(item.get("desc")),
                "category": _text(item.get("category")),
                "cure_way": _text(item.get("cure_way")),
                "cure_lasttime": _text(item.get("cure_lasttime")),
                "source": _text(item.get("source")) or "39疾病百科",
                "source_url": _text(item.get("source_url")),
                "symptom": _items(item.get("symptom")),
                "drug": _items(item.get("drug")),
                "check": _items(item.get("check")),
                "prevent": split_prevent(_text(item.get("prevent"))),
            })
    return rows


BUILD_CYPHER = """
UNWIND $rows AS row
MERGE (d:Disease {name: row.name})
SET d.desc = row.desc, d.category = row.category, d.source = row.source,
    d.source_url = row.source_url, d.cure_way = row.cure_way,
    d.cure_lasttime = row.cure_lasttime
FOREACH (s IN row.symptom |
    MERGE (n:Symptom {name: s}) SET n.source = row.source
    MERGE (d)-[:HAS_SYMPTOM]->(n))
FOREACH (s IN row.drug |
    MERGE (n:Drug {name: s}) SET n.source = row.source
    MERGE (d)-[:HAS_DRUG]->(n))
FOREACH (s IN row.check |
    MERGE (n:Check {name: s}) SET n.source = row.source
    MERGE (d)-[:NEED_CHECK]->(n))
FOREACH (s IN row.prevent |
    MERGE (n:Prevent {name: s}) SET n.source = row.source
    MERGE (d)-[:PREVENTS]->(n))
"""


def build(path=None, batch: int = 500) -> dict:
    """批量 UNWIND 建图，MERGE 保证重跑不翻倍。"""
    rows = load_rows(path)
    with driver().session() as session:
        session.run("CREATE INDEX disease_name IF NOT EXISTS FOR (d:Disease) ON (d.name)")
        for i in range(0, len(rows), batch):
            session.run(BUILD_CYPHER, rows=rows[i:i + batch])
    stats = graph_stats()
    logger.info("graph built: %s", stats)
    return {"rows": len(rows), **stats}


def graph_stats() -> dict:
    """返回各类节点数与关系数；连不上时抛出异常，由上层降级。"""
    with driver().session() as session:
        nodes = session.run(
            "MATCH (n) RETURN labels(n)[0] AS label, count(*) AS c ORDER BY c DESC"
        ).data()
        rels = session.run("MATCH ()-[r]->() RETURN count(r) AS c").single()
    total = sum(row["c"] for row in nodes)
    return {"nodes": total, "diseases": next((r["c"] for r in nodes if r["label"] == "Disease"), 0),
            "relations": rels["c"] if rels else 0, "labels": {r["label"]: r["c"] for r in nodes}}


def exists(name: str) -> bool:
    with driver().session() as session:
        row = session.run("MATCH (d:Disease {name: $name}) RETURN d.name AS name LIMIT 1", name=name).single()
    return bool(row)


def ask(name: str, intent: str) -> dict:
    """按意图拼参数化 Cypher，返回 (答案值列表, 实际执行的 Cypher)。"""
    with driver().session() as session:
        if intent == "ask_prevent":
            cypher = "MATCH (d:Disease {name: $name})-[:PREVENTS]->(p:Prevent) RETURN p.name AS value ORDER BY value"
            rows = session.run(cypher, name=name).data()
        elif intent in ("ask_plan", "ask_cycle"):
            prop = "cure_way" if intent == "ask_plan" else "cure_lasttime"
            cypher = f"MATCH (d:Disease {{name: $name}}) RETURN d.{prop} AS value"
            rows = session.run(cypher, name=name).data()
        elif intent == "ask_case":
            cypher = (
                "MATCH (d:Disease {name: $name}) "
                "OPTIONAL MATCH (d)-[:HAS_SYMPTOM]->(s:Symptom) "
                "OPTIONAL MATCH (d)-[:HAS_DRUG]->(g:Drug) "
                "OPTIONAL MATCH (d)-[:NEED_CHECK]->(c:Check) "
                "OPTIONAL MATCH (d)-[:PREVENTS]->(p:Prevent) "
                "RETURN d.desc AS desc, collect(DISTINCT s.name) AS symptoms, "
                "collect(DISTINCT g.name) AS drugs, collect(DISTINCT c.name) AS checks, "
                "collect(DISTINCT p.name) AS prevents"
            )
            rows = session.run(cypher, name=name).data()
        else:
            relation, label = INTENT_REL[intent]
            cypher = (f"MATCH (d:Disease {{name: $name}})-[:{relation}]->(m:{label}) "
                      "RETURN m.name AS value ORDER BY value")
            rows = session.run(cypher, name=name).data()
    values = [row["value"] for row in rows if row.get("value")]
    return {"values": values, "cypher": cypher, "rows": rows}
