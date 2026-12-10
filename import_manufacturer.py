"""把公开医院药品目录里的「药品-生产企业」补到图谱 Drug 节点（只改属性，不新建节点）。"""
import csv
import json
import re
import sys
from collections import defaultdict

import config
from neo4j import GraphDatabase


def norm(text: str) -> str:
    """去掉剂型前缀/商品名括号/集采标记，便于「(0.1g)富马酸喹硫平片」「阿卡波糖片(拜唐苹)」对齐。"""
    text = re.sub(r"[（(][^（）()]*[）)]", "", text or "")
    text = re.sub(r"^[\s\-—]*(国集|国|集|带量|基药)[\s\-—]*", "", text)
    text = re.sub(r"^\(?\d+(\.\d+)?\s*(mg|g|ml|μg|ug|IU|单位)\)?\s*", "", text, flags=re.I)
    return re.sub(r"[（）()\s·]", "", text)


def load_pairs(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    return [{"drug": (r.get("drug") or "").strip(), "manufacturer": (r.get("manufacturer") or "").strip(),
             "hospital": (r.get("hospital") or "").strip(), "url": (r.get("url") or "").strip()}
            for r in rows if r.get("drug") and r.get("manufacturer")]


def main() -> int:
    path = sys.argv[1] if len(sys.argv) > 1 else str(config.DATA_DIR / "hospital_drugs.csv")
    pairs = load_pairs(path)
    driver = GraphDatabase.driver(config.NEO4J_URI, auth=(config.NEO4J_USER, config.NEO4J_PASSWORD))
    with driver.session() as session:
        drugs = {r["name"]: r["name"] for r in session.run("MATCH (g:Drug) RETURN g.name AS name").data()}
        index = {norm(name): name for name in drugs}
        # 同一药名可能来自多家医院，先按药名聚合再一次性写入，避免逐条 MERGE
        grouped: dict[str, dict] = defaultdict(lambda: {"makers": [], "hospitals": []})
        matched, unmatched = 0, []
        for row in pairs:
            target = drugs.get(row["drug"]) or index.get(norm(row["drug"]))
            if not target:
                unmatched.append(row["drug"])
                continue
            item = grouped[target]
            if row["manufacturer"] not in item["makers"]:
                item["makers"].append(row["manufacturer"])
            if row["hospital"] and row["hospital"] not in item["hospitals"]:
                item["hospitals"].append(row["hospital"])
            matched += 1
        rows = [{"name": name, "makers": v["makers"], "hospitals": v["hospitals"],
                 "count": len(v["makers"])} for name, v in grouped.items()]
        session.run(
            "UNWIND $rows AS row "
            "MATCH (g:Drug {name: row.name}) "
            "SET g.manufacturers = row.makers, g.manufacturer_count = row.count, "
            "    g.manufacturer_source = '医院药品目录公示（政府网站）'",
            rows=rows)
    driver.close()
    report = {
        "目录记录": len(pairs),
        "匹配到图谱药品": matched,
        "图谱药品总数": len(drugs),
        "写入节点数": len(rows),
        "未匹配药名数": len(set(unmatched)),
        "未匹配示例": sorted(set(unmatched))[:15],
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
