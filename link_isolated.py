"""孤立疾病节点补链：ICD-10 编码层级 + 问答语料字面共现。

补链只用本地已有的两份权威/来源文件，不构造任何症状、药物、检查内容：
1. data/icd10/icd-10.csv（Gitee binlily/icd10-dictionary-crawler，Apache-2.0）
   → Disease -[:CLASSIFIED_AS]-> IcdCategory（分类节点带 chapter / chapter_name 属性）
   注：章节归属用属性承载，不建 IcdCategory→IcdChapter 边，保持「所有关系起点是 Disease」的图谱方向约束
2. data/corpus_qa/医药问答数据集_10000条.jsonl（Huatuo26M-Lite，Apache-2.0）
   → Disease -[:MENTIONED_IN]-> QAPair（病名在该条问答原文里字面出现，不做同义合并）

幂等：全部 MERGE，可重复执行。
"""
import csv
import json
import logging
from datetime import datetime

from neo4j import GraphDatabase

import config

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("link_isolated")

BATCH = 2000
QA_MAX_PER_DISEASE = 20

# ICD-10 章节（WHO 标准分章，公开编码规则，不是患者数据）
CHAPTERS = {
    "A": ("I", "某些传染病和寄生虫病"),
    "B": ("I", "某些传染病和寄生虫病"),
    "C": ("II", "肿瘤"),
    "D": ("III", "血液及造血器官疾病和某些涉及免疫机制的疾患"),
    "E": ("IV", "内分泌、营养和代谢疾病"),
    "F": ("V", "精神和行为障碍"),
    "G": ("VI", "神经系统疾病"),
    "H": ("VIII", "眼和附器疾病"),
    "I": ("IX", "循环系统疾病"),
    "J": ("X", "呼吸系统疾病"),
    "K": ("XI", "消化系统疾病"),
    "L": ("XII", "皮肤和皮下组织疾病"),
    "M": ("XIII", "肌肉骨骼系统和结缔组织疾病"),
    "N": ("XIV", "泌尿生殖系统疾病"),
    "O": ("XV", "妊娠、分娩和产褥期"),
    "P": ("XVI", "起源于围生期的某些情况"),
    "Q": ("XVII", "先天性畸形、变形和染色体异常"),
    "R": ("XVIII", "症状、体征和临床与实验室异常所见"),
    "S": ("XIX", "损伤、中毒和外因的某些其他后果"),
    "T": ("XIX", "损伤、中毒和外因的某些其他后果"),
    "V": ("XX", "疾病和死亡的外因"),
    "W": ("XX", "疾病和死亡的外因"),
    "X": ("XX", "疾病和死亡的外因"),
    "Y": ("XX", "疾病和死亡的外因"),
    "Z": ("XXI", "影响健康状态和与保健机构接触的因素"),
    "U": ("XXII", "特殊用途编码"),
}

JUNK_NAMES = ("无标题文档",)


def chapter_of(code: str) -> tuple[str, str]:
    """按 ICD-10 编码首字母定章；D 段按 D00-D48 肿瘤 / D50-D89 血液病拆分。"""
    head = (code or "")[:1].upper()
    if head == "D":
        try:
            number = int("".join(ch for ch in code[1:3] if ch.isdigit()) or 0)
        except ValueError:
            number = 0
        return ("II", "肿瘤") if number < 50 else CHAPTERS["D"]
    return CHAPTERS.get(head, ("", "未分章"))


def load_categories(path) -> dict:
    """类目码（前 3 位）→ 中文名，取 CSV 中码长恰好 3 位、名字最短的一条作为类目标题。"""
    names: dict[str, str] = {}
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for row in csv.reader(fh):
            if len(row) < 2:
                continue
            name, code = row[0].strip(), row[1].strip()
            if len(code) == 3 and name and (code not in names or len(name) < len(names[code])):
                names[code] = name
    return names


def icd_rows(session) -> list[dict]:
    rows = session.run(
        "MATCH (d:Disease) WHERE d.icd10 IS NOT NULL AND NOT (d)--() "
        "RETURN d.name AS disease, d.icd10 AS code"
    ).data()
    return rows


def link_icd(session, categories: dict) -> dict:
    rows = icd_rows(session)
    payload = []
    for row in rows:
        code = (row["code"] or "").strip()
        if not code:
            continue
        cat = code[:3]
        roman, title = chapter_of(code)
        if not roman:
            continue
        payload.append({"disease": row["disease"], "cat": cat, "cat_name": categories.get(cat, cat),
                        "chapter": roman, "chapter_name": title})

    for i in range(0, len(payload), BATCH):
        chunk = payload[i:i + BATCH]
        session.run(
            "UNWIND $rows AS row "
            "MATCH (d:Disease {name: row.disease}) "
            "MERGE (c:IcdCategory {code: row.cat}) "
            "ON CREATE SET c.name = row.cat_name, c.created_at = timestamp() "
            "SET c.chapter = row.chapter, c.chapter_name = row.chapter_name, c.updated_at = timestamp() "
            "MERGE (d)-[r:CLASSIFIED_AS]->(c) ON CREATE SET r.source = 'ICD-10'",
            rows=chunk,
        ).consume()
    return {"diseases": len(payload)}


def qa_texts(path) -> list[dict]:
    items = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            items.append({
                "id": str(row.get("id")),
                "question": row.get("question") or "",
                "answer": (row.get("answer") or "")[:600],
                "department": row.get("department") or "",
            })
    return items


def link_qa(session, qa_items: list[dict]) -> dict:
    orphans = [r["name"] for r in session.run(
        "MATCH (d:Disease) WHERE NOT (d)--() RETURN d.name AS name"
    ).data()]
    orphans = [n for n in orphans if n not in JUNK_NAMES]

    pairs = []
    for name in orphans:
        linked = 0
        for qa in qa_items:
            if name and (name in qa["question"] or name in qa["answer"]):
                pairs.append({"disease": name, **qa})
                linked += 1
                if linked >= QA_MAX_PER_DISEASE:
                    break

    for i in range(0, len(pairs), BATCH):
        session.run(
            "UNWIND $rows AS row "
            "MATCH (d:Disease {name: row.disease}) "
            "MERGE (q:QAPair {id: row.id}) "
            "ON CREATE SET q.question = row.question, q.answer = row.answer, "
            "  q.department = row.department, q.created_at = timestamp() "
            "MERGE (d)-[r:MENTIONED_IN]->(q) ON CREATE SET r.source = 'qa-corpus'",
            rows=pairs[i:i + BATCH],
        ).consume()
    return {"orphans": len(orphans), "edges": len(pairs)}


def link_all() -> dict:
    driver = GraphDatabase.driver(config.NEO4J_URI, auth=(config.NEO4J_USER, config.NEO4J_PASSWORD))
    before = {}
    try:
        with driver.session() as session:
            session.run("CREATE CONSTRAINT icd_category_code IF NOT EXISTS FOR (c:IcdCategory) REQUIRE c.code IS UNIQUE").consume()
            session.run("CREATE CONSTRAINT icd_chapter_code IF NOT EXISTS FOR (c:IcdChapter) REQUIRE c.code IS UNIQUE").consume()
            session.run("CREATE CONSTRAINT qa_pair_id IF NOT EXISTS FOR (q:QAPair) REQUIRE q.id IS UNIQUE").consume()
            before["isolated"] = session.run(
                "MATCH (d:Disease) WHERE NOT (d)--() RETURN count(d) AS c").single()["c"]

            icd = link_icd(session, load_categories(config.DATA_DIR / "icd10" / "icd-10.csv"))
            # 没有剩余孤立节点就不必加载 10,000 条问答语料，避免每次同步都多花几秒
            remaining = session.run(
                "MATCH (d:Disease) WHERE NOT (d)--() RETURN count(d) AS c").single()["c"]
            qa = link_qa(session, qa_texts(config.QA_CORPUS_PATH)) if remaining else {"orphans": 0, "edges": 0}

            junk = session.run(
                "MATCH (n) WHERE n.name IN $names DETACH DELETE n RETURN count(*) AS c",
                names=list(JUNK_NAMES)).single()["c"]

            after = {
                "isolated": session.run("MATCH (d:Disease) WHERE NOT (d)--() RETURN count(d) AS c").single()["c"],
                "nodes": session.run("MATCH (n) RETURN count(n) AS c").single()["c"],
                "relations": session.run("MATCH ()-[r]->() RETURN count(r) AS c").single()["c"],
            }
    finally:
        driver.close()

    result = {"at": datetime.now().isoformat(timespec="seconds"), "before": before,
              "icd": icd, "qa": qa, "junk_deleted": junk, "after": after}
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    with (config.LOG_DIR / "link_isolated.log").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(result, ensure_ascii=False) + "\n")
    logger.info("link_isolated %s", result)
    return result


if __name__ == "__main__":
    print(json.dumps(link_all(), ensure_ascii=False, indent=2))
