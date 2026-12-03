"""把结构化疾病数据导出成 RAG 语料 + 疾病词表。

数据源：疾病结构化数据_症状药物检查.jsonl（39 疾病百科，liuhuanyong/QASystemOnMedicalKG 整理）
产物：
  data/corpus/10_疾病结构化档案.jsonl   一条疾病一个 chunk，症状/药物/检查/预防同块
  resource/dict/disease_lexicon.json   疾病名词表，供问句侧最长匹配做落地校验
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT.parent / "疾病结构化数据_症状药物检查.jsonl"
CORPUS_OUT = ROOT / "data" / "corpus" / "10_疾病结构化档案.jsonl"
LEXICON_OUT = ROOT / "resource" / "dict" / "disease_lexicon.json"


def as_list(value, limit: int = 12) -> list[str]:
    if isinstance(value, list):
        items = [str(x).strip() for x in value]
    else:
        items = [x.strip() for x in str(value or "").replace("；", ";").split(";")]
    return [x for x in items if x][:limit]


def build_answer(row: dict) -> str:
    parts = []
    symptoms = as_list(row.get("symptom"))
    drugs = as_list(row.get("drug"))
    checks = as_list(row.get("check"))
    prevents = as_list(row.get("prevent"), 4)
    desc = str(row.get("desc") or "").strip()
    if desc:
        parts.append(f"疾病概述：{desc[:110]}")
    if symptoms:
        parts.append(f"常见症状：{'、'.join(symptoms)}")
    if drugs:
        parts.append(f"常用药物：{'、'.join(drugs)}")
    if checks:
        parts.append(f"常用检查：{'、'.join(checks)}")
    if prevents:
        parts.append(f"预防措施：{'；'.join(prevents)}")
    if row.get("cure_way"):
        parts.append(f"治疗方式：{'、'.join(as_list(row.get('cure_way')))}")
    if row.get("cure_lasttime"):
        parts.append(f"治疗周期：{'、'.join(as_list(row.get('cure_lasttime')))}")
    return "；".join(parts)


def collect_corpus_diseases() -> set[str]:
    """从 1 万条问答语料的 related_diseases 里补充病名，避免词表只覆盖结构化数据。"""
    path = ROOT / "data" / "corpus" / "医药问答数据集_10000条.jsonl"
    names: set[str] = set()
    if not path.exists():
        return names
    with path.open(encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            value = row.get("related_diseases")
            if isinstance(value, list):
                names.update(str(x).strip() for x in value if str(x).strip())
            elif value:
                names.update(x.strip() for x in str(value).replace("；", ";").split(";") if x.strip())
    return names


def main() -> int:
    if not SOURCE.exists():
        print(f"缺少数据源：{SOURCE}")
        return 1
    names: set[str] = set()
    written = 0
    with SOURCE.open(encoding="utf-8") as src, CORPUS_OUT.open("w", encoding="utf-8") as out:
        for line in src:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            name = str(row.get("name") or "").strip()
            answer = build_answer(row)
            if not name or len(answer) < 20:
                continue
            names.add(name)
            out.write(json.dumps({
                "question": name,
                "answer": answer,
                "department": str(row.get("category") or "").replace("疾病百科|", ""),
                "related_diseases": name,
            }, ensure_ascii=False) + "\n")
            written += 1
    names.update(collect_corpus_diseases())
    LEXICON_OUT.write_text(json.dumps(sorted(set(names)), ensure_ascii=False), encoding="utf-8")
    print(f"语料 {written} 条 -> {CORPUS_OUT}")
    print(f"疾病词表 {len(set(names))} 个 -> {LEXICON_OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
