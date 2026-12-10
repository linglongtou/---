"""Wikidata 疾病-药物补链：把 P2176 三元组映射到已有 Disease 节点上。

数据文件：data/wikidata/disease_drug_wikidata.jsonl（由 tools/fetch_wikidata_drug.py 生成，Wikidata CC0）
约束：
1. 只连图谱里已存在的 Disease，不新建疾病节点（否则又是一批孤立节点）
2. 药物不存在时新建 Drug 节点，source 标注 Wikidata，便于溯源
3. 关系沿用 HAS_DRUG，属性 source='wikidata'，与原有 39 百科来源区分
幂等：全部 MERGE。
"""
import json
import logging

from neo4j import GraphDatabase

import config

logger = logging.getLogger("wikidata_drug")
DATA_PATH = config.DATA_DIR / "wikidata" / "disease_drug_wikidata.jsonl"
BATCH = 1000


def load_rows() -> list[dict]:
    if not DATA_PATH.exists():
        logger.warning("缺少 %s，跳过 Wikidata 补链", DATA_PATH)
        return []
    rows = []
    with DATA_PATH.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def link_all() -> dict:
    rows = load_rows()
    if not rows:
        return {"pairs": 0, "matched": 0, "added": 0, "skipped": 0}

    driver = GraphDatabase.driver(config.NEO4J_URI, auth=(config.NEO4J_USER, config.NEO4J_PASSWORD))
    try:
        with driver.session() as session:
            names = {r["name"] for r in session.run("MATCH (d:Disease) RETURN d.name AS name").data()}
            pairs = [r for r in rows if r["disease"] in names]
            added = 0
            for start in range(0, len(pairs), BATCH):
                chunk = pairs[start:start + BATCH]
                result = session.run(
                    "UNWIND $rows AS row "
                    "MATCH (d:Disease {name: row.disease}) "
                    "MERGE (g:Drug {name: row.drug}) "
                    "ON CREATE SET g.source = 'Wikidata', g.qid = row.drug_qid, g.created_at = timestamp() "
                    "MERGE (d)-[r:HAS_DRUG]->(g) "
                    "ON CREATE SET r.source = 'wikidata', r.qid = row.disease_qid, r.created_at = timestamp()",
                    rows=chunk,
                )
                added += result.consume().counters.relationships_created
            isolated = session.run("MATCH (d:Disease) WHERE NOT (d)--() RETURN count(d) AS c").single()["c"]
    finally:
        driver.close()

    stats = {"pairs": len(rows), "matched": len(pairs), "added": added,
             "skipped": len(rows) - len(pairs), "isolated_after": isolated}
    logger.info("wikidata_drug %s", stats)
    return stats


if __name__ == "__main__":
    print(json.dumps(link_all(), ensure_ascii=False, indent=2))
