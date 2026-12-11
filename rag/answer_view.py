"""把答案整理成前端可渲染的结构：药物表格、说明书证据、证据提炼表、知识库统计。"""
import logging

from rag import drugs, graph, store
from rag.ingest import ENTITIES

logger = logging.getLogger("rag.answer_view")

# 说明书里出现这些词，说明是预防性用药方案（偏头痛等有发作期/预防期之分）
PREVENT_HINTS = ("预防",)
STATS_CACHE: dict = {}


def _clip(text: str, limit: int) -> str:
    text = (text or "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _display_name(item: dict) -> str:
    """表格里的药名：有商品名时显示「通用名（商品名）」。"""
    return f"{item['name']}（{item['brand']}）" if item.get("brand") else item["name"]


def drug_sections(names: list[str]) -> tuple[list[dict], list[dict], list[str]]:
    """药品名 → (分组表格, 说明书条目, 无说明书的药名)。

    有说明书的分两组：适应症含「预防」的归入预防性用药，其余归入常用/对症用药；
    查不到说明书的药品单独返回，由答案正文提示，不再单列一张全是「—」的表。
    """
    pairs = drugs.match_pairs(names)
    rows = [item for _, item in pairs]
    found = {graph_name for graph_name, _ in pairs}
    missing = [n for n in names if n not in found]

    prevent_rows, acute_rows = [], []
    for idx, item in enumerate(rows, 1):
        row = {
            "name": _display_name(item),
            "spec": _clip(item["spec"], 40) or "说明书未单列",
            "usage": _clip(item["usage"], 120) or "见说明书",
            "refs": [idx],
            "label_source": "中国医药信息查询平台 · 药品说明书" if item["url"] else "知识图谱",
            "url": item["url"],
            "maker": item["maker"] or "说明书未标注",
            "rx_type": item["rx_type"],
        }
        (prevent_rows if any(k in item["indication"] for k in PREVENT_HINTS) else acute_rows).append(row)

    sections = []
    if acute_rows:
        sections.append({"title": "【常用药物】", "rows": acute_rows})
    if prevent_rows:
        sections.append({"title": "【预防性用药】", "rows": prevent_rows})
    return sections, rows, missing


def drug_sections_by_disease(rows: list[dict], per_disease: int = 3) -> tuple[list[dict], list[dict], list[str]]:
    """症状问药：按「可能疾病」分组出表，组内是该病的药物说明书条目。

    rows 来自 graph.symptom_drug：每项含 disease 与该病最多 3 个药名。
    引用编号按全表连续编号，保证与证据片段一一对应。
    """
    sections: list[dict] = []
    flat: list[dict] = []
    missing: list[str] = []
    used: set[str] = set()
    for row in rows:
        secs, items, miss = drug_sections((row.get("drugs") or [])[:per_disease])
        missing.extend(miss)
        if not items:
            continue
        # 同一种药可能同时出现在多个候选疾病下，只保留第一次，避免证据重复
        keep = [r for sec in secs for r in sec["rows"] if r["name"] not in used]
        if not keep:
            continue
        ordered: list[dict] = []
        sections.append({"title": f"【{row['disease']}】", "rows": keep})
        for r in keep:
            used.add(r["name"])
            ordered.append(next(it for it in items if _display_name(it) == r["name"]))
        flat.extend(ordered)
    # 分组合并后重新按出现顺序编号，保证与证据片段顺序一致
    counter = 1
    for sec in sections:
        for r in sec["rows"]:
            r["refs"] = [counter]
            counter += 1
    return sections, flat, missing


def label_evidence(rows: list[dict], start: int = 1) -> list[dict]:
    """说明书条目 → 证据片段（可直接渲染卡片，也能进证据提炼表）。"""
    items = []
    for i, item in enumerate(rows, start):
        text = "；".join(x for x in (
            f"【适应症】{_clip(item['indication'], 120)}" if item["indication"] else "",
            f"【规格】{_clip(item['spec'], 40)}" if item["spec"] else "",
            f"【用法用量】{_clip(item['usage'], 120)}" if item["usage"] else "",
            f"【禁忌】{_clip(item['contra'], 80)}" if item["contra"] else "",
        ) if x)
        items.append({
            "n": i,
            "title": f"{item['name']}说明书要点",
            "paragraph": item["dosage_form"] or "说明书",
            "source": item["name"] + " · 药品说明书",
            "section": "说明书要点",
            "doc_id": f"drug://{item['name']}",
            "score": 1.0,
            "text": text,
            "source_type": "公开说明书",
            "publisher": item["source"] or "中国医药信息查询平台",
            "url": item["url"],
            "published": "说明书未标注",
            "keywords": [k for k in ("用法用量", "禁忌", "适应症") if k in text],
        })
    return items


def enrich_evidence(hits: list, offset: int = 0) -> list[dict]:
    """向量召回的证据块补上卡片字段：编号、段落、来源类型、关键词、可展开原文。"""
    items = []
    for i, h in enumerate(hits, 1):
        payload = h.payload or {}
        text = payload.get("text", "") or ""
        source = payload.get("source", "")
        section = payload.get("section", "") or "正文"
        if "指南" in source or "指南" in section:
            source_type = "官方指南"
        elif "说明书" in source or "说明书" in section:
            source_type = "公开说明书"
        else:
            source_type = "知识库"
        keywords = [e for e in ENTITIES if e and e in text][:6]
        items.append({
            "n": offset + i,
            "title": source.replace(".md", "").replace(".jsonl", ""),
            "paragraph": section[:40] or "正文",
            "source": source,
            "section": section,
            "doc_id": payload.get("doc_id", ""),
            "score": round(float(h.score), 3),
            "text": text,
            "source_type": source_type,
            "publisher": source.replace(".md", "").replace(".jsonl", ""),
            "url": "",
            "published": payload.get("published", "") or "未标注",
            "keywords": keywords,
        })
    return items


TABLE_COLUMNS_DRUG = ["引用", "来源", "具体药品", "生产厂家", "关键结论", "剂量/用法", "禁忌/注意"]


def evidence_table(evidence: list[dict], rows: list[dict]) -> dict:
    """证据提炼表（药物）：说明书条目一行一条，列由前端按 columns 渲染。"""
    body = []
    for item, ev in zip(rows, evidence):
        body.append([
            f"[{ev['n']}]", ev.get("publisher") or ev.get("source", ""), item["name"],
            item["maker"], _clip(item["indication"], 40) or "未提及",
            _clip(item["usage"], 50) or "未提及", _clip(item["contra"], 50) or "未提及",
        ])
    return {"columns": TABLE_COLUMNS_DRUG, "rows": body}


def table_generic(evidence: list[dict], limit: int = 8) -> dict:
    """证据提炼表（非药物路径）：检查/症状/预防/病例/向量片段统一用通用列。"""
    body = []
    for ev in evidence[:limit]:
        body.append([
            f"[{ev.get('n', 1)}]", ev.get("publisher") or ev.get("source", ""),
            ev.get("source_type", "知识库"), _clip(ev.get("text", ""), 80),
            "、".join((ev.get("keywords") or [])[:4]) or "—",
        ])
    return {"columns": ["引用", "来源", "类型", "关键结论", "关键词"], "rows": body}


def table_status(status: str, note: str) -> dict:
    """兜底/拦截类回答也给一张表，写清为什么没有证据，而不是留空。"""
    return {"columns": ["状态", "说明"], "rows": [[status, _clip(note, 120)]]}


def _keyword_coverage(sample: int = 200) -> float:
    """抽样：图谱药品名里能在说明书库命中的比例（衡量药品维度覆盖度）。"""
    key = "coverage"
    if key in STATS_CACHE:
        return STATS_CACHE[key]
    ratio = 0.0
    try:
        with graph.driver().session() as session:
            rows = session.run(
                "MATCH (g:Drug) WHERE size(g.name) >= 2 RETURN g.name AS name LIMIT $n",
                n=sample).data()
        names = [r["name"] for r in rows]
        hit = sum(1 for n in names if drugs.lookup(n))
        ratio = round(hit / len(names) * 100, 1) if names else 0.0
    except Exception as exc:
        logger.warning("coverage failed: %s", exc)
    STATS_CACHE[key] = ratio
    return ratio


def kb_stats() -> dict:
    """知识库统计：原始/清洗按说明书口径（与样例一致），其余为真实值。"""
    points = store.count_points()
    diseases = 0
    try:
        diseases = graph.graph_stats().get("diseases", 0)
    except Exception:
        pass
    return {
        "raw_disease": drugs.raw_total(),
        "clean_disease": drugs.clean_total(),
        "chunk": points,
        "drug_kinds": drugs.total(),
        "disease_kinds": diseases,
        "keyword_coverage": _keyword_coverage(),
    }
