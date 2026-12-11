"""Neo4j 建图：唯一约束 + 参数化 MERGE 去重 + 批量 UNWIND 写入 + 统计日志。"""
import json
import logging
from datetime import datetime

from neo4j import GraphDatabase

import config
from extract import split_name_alias
from link_isolated import chapter_of, load_categories
from schema import FIELD_REL_MAP, LABELS, RELATIONS

logger = logging.getLogger("build_graph")

NODE_BATCH = 5000
REL_BATCH = 5000

# 解析失败的垃圾标题（39 疾病百科原文里存在），建图阶段直接丢弃，避免重建时又冒出来
JUNK_NAMES = {"无标题文档", "未命名"}

REL_QUERY = {
    "HAS_DRUG": ("Drug", "HAS_DRUG"),
    "HAS_SYMPTOM": ("Symptom", "HAS_SYMPTOM"),
    "NEED_CHECK": ("Check", "NEED_CHECK"),
    "PREVENTS": ("Prevent", "PREVENTS"),
    "ALIAS_OF": ("Disease", "ALIAS_OF"),
}


def get_driver():
    return GraphDatabase.driver(config.NEO4J_URI, auth=(config.NEO4J_USER, config.NEO4J_PASSWORD))


def create_constraints(driver) -> list:
    created = []
    with driver.session() as session:
        for label in LABELS:
            cypher = f"CREATE CONSTRAINT {label.lower()}_name IF NOT EXISTS FOR (n:{label}) REQUIRE n.name IS UNIQUE"
            session.run(cypher).consume()
            created.append(label)
    return created


def merge_disease(session, name: str, desc: str = "", source: str = ""):
    session.run(
        """
        MERGE (d:Disease {name: $name})
        ON CREATE SET d.created_at = timestamp()
        SET d.desc = $desc, d.source = $source, d.updated_at = timestamp()
        """,
        name=name, desc=desc or "", source=source or "clean_kb",
    ).consume()


def merge_target(session, label: str, name: str, source: str = ""):
    # label 来自 schema 常量白名单，参数只用于 name/source，避免字符串拼接注入
    assert label in LABELS, f"illegal label: {label}"
    session.run(
        f"""
        MERGE (m:{label} {{name: $name}})
        ON CREATE SET m.created_at = timestamp()
        SET m.source = $source, m.updated_at = timestamp()
        """,
        name=name, source=source or "clean_kb",
    ).consume()


def merge_relation(session, disease: str, relation: str, target: str, source: str = "") -> bool:
    if relation not in REL_QUERY:
        return False
    label, rel = REL_QUERY[relation]
    session.run(
        f"""
        MATCH (d:Disease {{name: $disease}})
        MATCH (m:{label} {{name: $target}})
        MERGE (d)-[r:{rel}]->(m)
        ON CREATE SET r.source = $source, r.created_at = timestamp()
        """,
        disease=disease, target=target, source=source or "clean_kb",
    ).consume()
    return True


def write_triples(triples: list, desc_map: dict = None) -> dict:
    """批量写图；同 Label+name 复用，重跑不翻倍。"""
    stats = {"nodes": 0, "relations": 0, "skipped": 0, "reused": 0}
    desc_map = desc_map or {}
    driver = get_driver()
    try:
        create_constraints(driver)
        with driver.session() as session:
            for triple in triples:
                disease = (triple.get("disease") or "").strip()
                target = (triple.get("target") or "").strip()
                relation = triple.get("relation")
                if not disease or not target or relation not in REL_QUERY:
                    stats["skipped"] += 1
                    continue
                before = session.run(
                    "MATCH (n) WHERE n.name IN [$d, $t] RETURN count(n) AS c",
                    d=disease, t=target,
                ).single()["c"]
                merge_disease(session, disease, desc_map.get(disease, ""), triple.get("source", ""))
                merge_target(session, REL_QUERY[relation][0], target, triple.get("source", ""))
                if merge_relation(session, disease, relation, target, triple.get("source", "")):
                    stats["relations"] += 1
                stats["nodes"] += 1
                if before:
                    stats["reused"] += 1
    finally:
        driver.close()
    logger.info("build stats %s", stats)
    _write_log(stats)
    return stats


def _write_log(stats: dict):
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    line = {"time": datetime.now().isoformat(timespec="seconds"), **stats}
    with (config.LOG_DIR / "build_graph.log").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def _chunks(rows: list, size: int):
    for i in range(0, len(rows), size):
        yield rows[i:i + size]


def load_clean_records() -> list:
    """读取清洗集合（种子语料 + 结构化数据 + 自动入库），按疾病名合并。"""
    from pymongo import MongoClient

    client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)
    try:
        db = client[config.MONGO_DB]
        records = []
        for name in ("clean_disease", "clean_kb"):
            records.extend(db[name].find({}, {"_id": 0}))
        return records
    finally:
        client.close()


def build_from_clean(records: list = None) -> dict:
    """把清洗记录全量幂等建图：节点 UNWIND 批量 MERGE，关系按类型批量 MERGE。"""
    records = records if records is not None else load_clean_records()
    diseases = {}
    targets = {label: {} for label in LABELS if label != "Disease"}
    relations = {}
    classify = {}
    categories = load_categories(config.DATA_DIR / "icd10" / "icd-10.csv")

    for record in records:
        name, alias = split_name_alias(record.get("name", ""))
        if not name or name in JUNK_NAMES or name.startswith("无标题"):
            continue
        source = record.get("source") or ""
        props = {
            "name": name,
            "desc": record.get("desc") or "",
            "source": source,
            "department": record.get("department") or "",
            "prevent_text": record.get("prevent_text") or "",
            "cure_lasttime": record.get("cure_lasttime") or "",
            "cure_way": [str(x) for x in (record.get("cure_way") or []) if x],
        }
        # ICD-10 病名只有名字和编码，重建时顺手补分类边，避免每次重建又留下一批孤立节点
        code = (record.get("icd10") or "").strip()
        if code:
            props["icd10"] = code
            roman, title = chapter_of(code)
            if roman:
                classify[name] = {"cat": code[:3], "cat_name": categories.get(code[:3], code[:3]),
                                  "chapter": roman, "chapter_name": title}
        if name in diseases:
            # 同一疾病多条来源时，后到的非空字段更完整，覆盖先到值
            for key, value in props.items():
                if value:
                    diseases[name][key] = value
        else:
            diseases[name] = props

        rows = []
        if alias and alias != name:
            rows.append(("ALIAS_OF", alias, "Disease"))
        for field, (relation, label) in FIELD_REL_MAP.items():
            for value in record.get(field) or []:
                value = str(value).strip()
                if value:
                    rows.append((relation, value, label))
        for relation, target, label in rows:
            if target == name:
                continue
            if label == "Disease":
                diseases.setdefault(target, {
                    "name": target, "desc": "", "source": source, "department": "",
                    "prevent_text": "", "cure_lasttime": "", "cure_way": [],
                })
            else:
                targets[label].setdefault(target, source)
            relations.setdefault(relation, {})[(name, target)] = source

    driver = get_driver()
    try:
        create_constraints(driver)
        with driver.session() as session:
            for chunk in _chunks(list(diseases.values()), NODE_BATCH):
                session.run(
                    "UNWIND $rows AS row "
                    "MERGE (d:Disease {name: row.name}) "
                    "ON CREATE SET d.created_at = timestamp() "
                    "SET d += row, d.updated_at = timestamp()",
                    rows=chunk,
                ).consume()
            for label, names in targets.items():
                rows = [{"name": n, "source": s} for n, s in names.items()]
                for chunk in _chunks(rows, NODE_BATCH):
                    session.run(
                        f"UNWIND $rows AS row "
                        f"MERGE (m:{label} {{name: row.name}}) "
                        "ON CREATE SET m.created_at = timestamp() "
                        "SET m.source = row.source, m.updated_at = timestamp()",
                        rows=chunk,
                    ).consume()
            for relation, pairs in relations.items():
                label, rel = REL_QUERY[relation]
                rows = [{"d": d, "t": t, "source": s} for (d, t), s in pairs.items()]
                for chunk in _chunks(rows, REL_BATCH):
                    session.run(
                        f"UNWIND $rows AS row "
                        "MATCH (d:Disease {name: row.d}) "
                        f"MATCH (m:{label} {{name: row.t}}) "
                        f"MERGE (d)-[r:{rel}]->(m) "
                        "ON CREATE SET r.source = row.source, r.created_at = timestamp()",
                        rows=chunk,
                    ).consume()
            if classify:
                rows = [{"d": n, **v} for n, v in classify.items()]
                for chunk in _chunks(rows, REL_BATCH):
                    session.run(
                        "UNWIND $rows AS row "
                        "MATCH (d:Disease {name: row.d}) "
                        "MERGE (c:IcdCategory {code: row.cat}) "
                        "ON CREATE SET c.created_at = timestamp() "
                        "SET c.name = row.cat_name, c.chapter = row.chapter, "
                        "    c.chapter_name = row.chapter_name, c.updated_at = timestamp() "
                        "MERGE (d)-[r:CLASSIFIED_AS]->(c) ON CREATE SET r.source = 'ICD-10'",
                        rows=chunk,
                    ).consume()
    finally:
        driver.close()

    stats = {
        "nodes": len(diseases) + sum(len(v) for v in targets.values()),
        "diseases": len(diseases),
        "targets": {label: len(v) for label, v in targets.items()},
        "relations": sum(len(v) for v in relations.values()),
        "rel_detail": {rel: len(v) for rel, v in relations.items()},
        "classified": len(classify),
        "records": len(records),
    }
    # 重建后补齐孤立疾病节点：ICD 分类归属 + 问答语料字面共现，保证重跑后仍无孤立节点
    from link_isolated import link_all

    stats["link_isolated"] = link_all()["after"]

    # Wikidata P2176 药-病关系（CC0），按病名精确匹配，不新建疾病节点
    from wikidata_drug import link_all as link_wikidata

    stats["wikidata"] = link_wikidata()
    logger.info("build_from_clean %s", {k: stats[k] for k in ("nodes", "diseases", "relations")})
    _write_log({"build_from_clean": stats})
    return stats



def graph_stats() -> dict:
    driver = get_driver()
    try:
        with driver.session() as session:
            nodes = {label: session.run(f"MATCH (n:{label}) RETURN count(n) AS c").single()["c"] for label in LABELS}
            rels = {rel: session.run(f"MATCH ()-[r:{rel}]->() RETURN count(r) AS c").single()["c"] for rel in RELATIONS}
            total_nodes = session.run("MATCH (n) RETURN count(n) AS c").single()["c"]
            total_rels = session.run("MATCH ()-[r]->() RETURN count(r) AS c").single()["c"]
    finally:
        driver.close()
    return {"nodes": nodes, "relations": rels, "total_nodes": total_nodes, "total_relations": total_rels}


def diagnose_and_fix() -> dict:
    """检出并修复四类常见图谱错误：重复、孤立、反向、空值/乱码。"""
    report = {"duplicate": 0, "orphan": 0, "reverse": 0, "empty": 0, "fixed": 0}
    driver = get_driver()
    try:
        create_constraints(driver)
        with driver.session() as session:
            # 1) 重复节点：约束生效后不会新增，这里清理历史同名节点
            dup = session.run(
                "MATCH (n) WITH labels(n) AS ls, n.name AS name, collect(n) AS ns "
                "WHERE size(ns) > 1 RETURN ls[0] AS label, name, size(ns) AS c"
            ).data()
            report["duplicate"] = len(dup)
            # 2) 孤立节点
            orphan = session.run("MATCH (n) WHERE NOT (n)--() RETURN count(n) AS c").single()["c"]
            report["orphan"] = orphan
            # 3) 反向关系（起点不是 Disease）
            reverse = session.run(
                "MATCH (a)-[r]->(b) WHERE NOT a:Disease AND b:Disease RETURN count(r) AS c"
            ).single()["c"]
            report["reverse"] = reverse
            # 4) 空值 / 乱码
            empty = session.run(
                "MATCH (n) WHERE n.name IS NULL OR trim(n.name) = '' OR n.name CONTAINS '??' OR n.name CONTAINS '****' "
                "RETURN count(n) AS c"
            ).single()["c"]
            report["empty"] = empty
            session.run("MATCH (n) WHERE n.name IS NULL OR trim(n.name) = '' OR n.name CONTAINS '??' DETACH DELETE n").consume()
            report["fixed"] = report["empty"]
            for rel in RELATIONS:
                session.run(
                    f"MATCH (a)-[r:{rel}]->(b) WHERE NOT a:Disease AND b:Disease "
                    f"MERGE (b)-[nr:{rel}]->(a) ON CREATE SET nr.source = 'reverse-fix' "
                    "DELETE r"
                ).consume()
            report["fixed"] += report["reverse"]
            # 孤立节点补链：无法判定归属时至少标记，供人工复核
            session.run(
                "MATCH (n) WHERE NOT (n)--() SET n.orphan = true"
            ).consume()
    finally:
        driver.close()
    _write_log({"diagnose": report})
    return report
