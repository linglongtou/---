"""图谱层：把结构化疾病数据建成 Neo4j 图，并回答由意图驱动的参数化 Cypher 查询。"""
import json
import logging
from pathlib import Path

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


WIKIDATA_CYPHER = """
UNWIND $rows AS row
MERGE (d:Disease {name: row.disease})
MERGE (g:Drug {name: row.drug}) ON CREATE SET g.source = 'Wikidata'
MERGE (d)-[:HAS_DRUG]->(g)
"""


def load_wikidata_drugs(path=None) -> list[dict]:
    """读取 Wikidata 疾病-药物关系；文件缺失时返回空表，不影响百科主数据建图。"""
    file = Path(path or config.WIKIDATA_FILE)
    if not file.exists():
        logger.warning("wikidata file missing: %s", file)
        return []
    rows = []
    with file.open(encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            disease, drug = _text(item.get("disease")), _text(item.get("drug"))
            if disease and drug:
                rows.append({"disease": disease, "drug": drug})
    return rows


def build(path=None, batch: int = 500) -> dict:
    """批量 UNWIND 建图，MERGE 保证重跑不翻倍。"""
    rows = load_rows(path)
    extra = load_wikidata_drugs()
    with driver().session() as session:
        session.run("CREATE INDEX disease_name IF NOT EXISTS FOR (d:Disease) ON (d.name)")
        # 症状问药是反向查询，Symptom 无索引时每次全量扫关系
        session.run("CREATE INDEX symptom_name IF NOT EXISTS FOR (s:Symptom) ON (s.name)")
        session.run("CREATE INDEX drug_name IF NOT EXISTS FOR (g:Drug) ON (g.name)")
        for i in range(0, len(rows), batch):
            session.run(BUILD_CYPHER, rows=rows[i:i + batch])
        for i in range(0, len(extra), batch):
            session.run(WIKIDATA_CYPHER, rows=extra[i:i + batch])
    stats = graph_stats()
    logger.info("graph built: %s", stats)
    return {"rows": len(rows), "wikidata_rows": len(extra), **stats}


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


_VOCAB: list[str] = []


def vocabulary() -> list[str]:
    """图谱里的疾病 / 症状 / 药品名（懒加载，进程内缓存）。

    只用图谱已有的名字，不做任何同义扩展；图谱不可用时返回空表。
    """
    global _VOCAB
    if _VOCAB:
        return _VOCAB
    try:
        with driver().session() as session:
            rows = session.run(
                "MATCH (n) WHERE n:Disease OR n:Symptom OR n:Drug "
                "RETURN n.name AS name").data()
        _VOCAB = [r["name"] for r in rows if r["name"]]
        logger.info("graph vocabulary: %s names", len(_VOCAB))
    except Exception as exc:
        logger.warning("graph vocabulary failed: %s", exc)
        _VOCAB = []
    return _VOCAB


_SYMPTOMS: list[str] = []


def symptoms() -> list[str]:
    """症状节点名，按长度降序，用于从口语问句里捞症状候选（如「小腿抽筋」→ 抽筋）。"""
    global _SYMPTOMS
    if _SYMPTOMS:
        return _SYMPTOMS
    try:
        with driver().session() as session:
            rows = session.run("MATCH (s:Symptom) RETURN s.name AS name").data()
        _SYMPTOMS = sorted({r["name"] for r in rows if r["name"]}, key=len, reverse=True)
        logger.info("graph symptoms: %s", len(_SYMPTOMS))
    except Exception as exc:
        logger.warning("graph symptoms failed: %s", exc)
        _SYMPTOMS = []
    return _SYMPTOMS


def symptom_drug(names: list[str]) -> dict:
    """症状本身没有直接药物：走 症状→疾病→药物 两跳。

    问句里可能同时出现多个症状（胸闷+气短），按「命中的症状个数」优先排序，
    避免把只沾一个症状的罕见病排到前面；再按药物条目数排序。
    """
    cypher = (
        "MATCH (d:Disease)-[:HAS_SYMPTOM]->(s:Symptom) WHERE s.name IN $names "
        "WITH d, count(DISTINCT s) AS hits, collect(DISTINCT s.name) AS matched "
        "MATCH (d)-[:HAS_DRUG]->(g:Drug) WHERE size(g.name) >= 2 "
        "WITH d, hits, matched, count(g) AS n, collect(g.name)[0..3] AS drugs "
        "RETURN d.name AS disease, hits, matched, n, drugs ORDER BY hits DESC, n DESC LIMIT 5"
    )
    with driver().session() as session:
        rows = session.run(cypher, names=names).data()
    return {"rows": rows, "cypher": cypher}


def symptom_disease(names: list[str]) -> dict:
    """症状 → 可能疾病：反向遍历 Symptom<-HAS_SYMPTOM-Disease，同样优先命中症状多的疾病。"""
    cypher = (
        "MATCH (s:Symptom)<-[:HAS_SYMPTOM]-(d:Disease) WHERE s.name IN $names "
        "WITH d, count(DISTINCT s) AS hits, collect(DISTINCT s.name) AS matched "
        "RETURN d.name AS disease, hits, matched ORDER BY hits DESC, disease LIMIT 8"
    )
    with driver().session() as session:
        rows = session.run(cypher, names=names).data()
    return {"rows": rows, "cypher": cypher}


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
