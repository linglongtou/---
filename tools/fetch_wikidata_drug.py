"""从 Wikidata 拉取「药物用于治疗某疾病」(P2176) 的中文三元组，落 JSONL。

数据源：Wikidata（CC0），属性 P2176 "drug used for treatment"。
只取同时有中文标签的疾病与药物，避免英文名污染图谱。
"""
import json
from pathlib import Path

import requests

SPARQL = """
SELECT ?disease ?diseaseLabel ?drug ?drugLabel WHERE {
  ?disease wdt:P2176 ?drug .
  ?disease rdfs:label ?diseaseLabel . FILTER(lang(?diseaseLabel) = "zh")
  ?drug rdfs:label ?drugLabel . FILTER(lang(?drugLabel) = "zh")
}
"""
OUT = Path(__file__).resolve().parent.parent / "data" / "wikidata" / "disease_drug_wikidata.jsonl"


def fetch() -> list[dict]:
    resp = requests.get(
        "https://query.wikidata.org/sparql",
        params={"format": "json", "query": SPARQL},
        headers={"User-Agent": "medqa-course/1.0 (educational use)"},
        timeout=180,
    )
    resp.raise_for_status()
    rows = resp.json()["results"]["bindings"]
    seen, out = set(), []
    for row in rows:
        disease = row["diseaseLabel"]["value"].strip()
        drug = row["drugLabel"]["value"].strip()
        if not disease or not drug or (disease, drug) in seen:
            continue
        seen.add((disease, drug))
        out.append({
            "disease": disease,
            "drug": drug,
            "disease_qid": row["disease"]["value"].rsplit("/", 1)[-1],
            "drug_qid": row["drug"]["value"].rsplit("/", 1)[-1],
        })
    return out


if __name__ == "__main__":
    rows = fetch()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"写入 {len(rows)} 条 -> {OUT}")
