"""问句 → 意图分类 + 实体识别 → 图谱 Cypher 优先、向量混合检索兜底 → 引用校验，输出分段耗时。"""
import contextlib
import logging
import re
import time

from config import (LOG_DIR, RAG_CLARIFY_SCORE, RAG_MIN_SCORE,
                    RAG_TOP_K, RAG_TOP_N)
from rag import embed, graph, lexicon, store
from rag import answer_view
from rag import drugs
from rag import intent as intent_mod
from rag import synonyms
from rag.ingest import ENTITIES
from rag.llm import generate, mode_label, redact

logger = logging.getLogger("rag.pipeline")
if not logger.handlers:
    _handler = logging.FileHandler(LOG_DIR / "pipeline.log", encoding="utf-8")
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)

SAFETY_NOTE = "以上仅供参考，不能替代专业诊断，用药需遵医嘱，如症状加重或持续不缓解请及时就医。"

FALLBACKS = {
    "empty": f"未在知识库中检索到与该问题相关的可靠资料，暂不提供推测性回答。{SAFETY_NOTE}",
    "clarify": f"没有完全理解您的问题，请补充具体疾病、症状或药品名称后重新提问。{SAFETY_NOTE}",
    "safety": f"您描述的情况可能涉及较高风险，请立即前往医院急诊或拨打 120，由医生面诊判断。{SAFETY_NOTE}",
    "api_error": f"答案生成服务暂时不可用，无法给出可靠回答，请稍后重试。{SAFETY_NOTE}",
    "empty_disease": "知识库暂未收录「{entity}」的相关资料，为避免误导不作推断性回答。"
                     "建议换个说法或前往医院咨询专科医生。" + SAFETY_NOTE,
}

# 命中即判定高风险，无需其他限定词
ALWAYS_RISK = ("孕妇", "怀孕", "孕期", "哺乳", "婴儿", "新生儿", "昏迷", "抽搐", "大出血", "休克",
               "自杀", "中毒", "误服", "半瓶", "吐血", "咯血", "咳血", "便血", "晕倒", "叫不醒",
               "窒息", "心跳骤停", "意识不清", "意识丧失", "高热不退")

# 普通症状词：单独出现不升级，需搭配「突然/剧烈/持续/加重/儿童/老人/急救」等限定词
SYMPTOM_RISK = ("胸痛", "胸闷", "心慌", "气短", "呼吸困难", "心悸", "剧痛")
RISK_QUALIFIER = ("突然", "剧烈", "持续", "加重", "儿童", "小孩", "婴儿", "老人", "急救", "高热", "高烧")

HIGH_RISK = ALWAYS_RISK

# 长文本病例：超过阈值按句子切片，分别检索后按分数合并，避免整段病例被压成一个向量
CASE_SPLIT_THRESHOLD = 120
CASE_CHUNK_MAX = 120
CASE_CHUNK_LIMIT = 6

# 图谱答案模板（与意图一一对应，查不到值时整条查询降级为向量链路）
GRAPH_TEMPLATES = {
    intent_mod.INTENT_ASK_DRUG: "关于「{e}」，知识图谱中记录的常用药物有：{v}。",
    intent_mod.INTENT_ASK_SYMPTOM: "「{e}」的常见症状包括：{v}。",
    intent_mod.INTENT_ASK_CHECK: "针对「{e}」，通常需要做的检查有：{v}。",
    intent_mod.INTENT_ASK_PREVENT: "预防「{e}」的常见措施包括：{v}。",
    intent_mod.INTENT_ASK_PLAN: "「{e}」的常见治疗方式：{v}。",
    intent_mod.INTENT_ASK_CYCLE: "「{e}」的治疗周期：{v}。",
}


def split_case(text: str) -> list[str]:
    """按句号/问号/分号/换行把病例切成 ≤120 字的片段，最多 6 段。"""
    chunks, buf = [], ""
    for part in re.split(r"(?<=[。！？；\n])", text or ""):
        part = part.strip()
        if not part:
            continue
        if len(buf) + len(part) <= CASE_CHUNK_MAX:
            buf += part
        else:
            if buf:
                chunks.append(buf)
            buf = part[:CASE_CHUNK_MAX]
        if len(chunks) >= CASE_CHUNK_LIMIT:
            break
    if buf and len(chunks) < CASE_CHUNK_LIMIT:
        chunks.append(buf)
    return chunks or [text[:CASE_CHUNK_MAX]]


class Timer:
    """分段计时：embed / search / llm / verify / cypher + total。"""

    def __init__(self):
        self.steps: dict = {}
        self._start = time.perf_counter()

    @contextlib.contextmanager
    def step(self, name: str):
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.steps[name] = round((time.perf_counter() - t0) * 1000, 2)

    def fill_zero(self, names) -> None:
        """图谱链路不走向量，缺失的分段补 0，保证响应耗时字段始终是五段。"""
        for name in names:
            self.steps.setdefault(name, 0.0)

    def dump(self) -> dict:
        self.steps["total"] = round((time.perf_counter() - self._start) * 1000, 2)
        return dict(self.steps)


def result(answer: str, status: str, timings: dict, question: str = "",
           entities: list | None = None, evidence: list | None = None, chunks: int = 0,
           intent_info: dict | None = None, source: str = "rag", cypher: str = "",
           aliases: list | None = None, normalized: str = "",
           sections: list | None = None, table: list | None = None, path: str = "") -> dict:
    data = {
        "status": status,
        "answer": answer,
        "question": question,
        "entity": entities or [],
        "model": mode_label(),
        "evidence": evidence or [],
        "timings": timings,
        "safety_notice": SAFETY_NOTE,
        "answer_source": source,
    }
    if intent_info:
        data["intent"] = intent_info.get("intent")
        data["intent_cn"] = intent_info.get("intent_cn")
    if cypher:
        data["cypher"] = cypher
    if aliases:
        data["aliases"] = aliases
    if normalized and normalized != question:
        data["normalized"] = normalized
    if chunks > 1:
        data["case_chunks"] = chunks
    if sections:
        data["answer_sections"] = sections
    if table:
        data["evidence_table"] = table
    if path:
        data["path"] = path
    return data


def match_entities(question: str, entities: list[str] | None = None) -> list[str]:
    """词典最长匹配：先长后短，命中即从剩余文本移除，避免「感冒」吃掉「风热感冒」。"""
    pool = entities if entities is not None else ENTITIES
    found: list[str] = []
    remaining = question or ""
    for entity in pool:
        if entity and entity in remaining:
            found.append(entity)
            remaining = remaining.replace(entity, " ")
    return found


def high_risk(question: str) -> bool:
    text = question or ""
    if any(k in text for k in ALWAYS_RISK):
        return True
    # 普通症状词需搭配风险限定词，避免「经常心慌胸闷」这类普通问诊被误判为急症
    return any(k in text for k in SYMPTOM_RISK) and any(k in text for k in RISK_QUALIFIER)


def citation_coverage_ok(answer: str, n: int) -> bool:
    """每个事实句都要带有效 [n]，且编号不越界；安全提示句可豁免。"""
    refs = [int(x) for x in re.findall(r"\[(\d+)\]", answer or "")]
    if not refs:
        return False
    if any(r < 1 or r > n for r in refs):
        return False
    # 分号是句内停顿，不是句子边界；否则一条带分号的原文会被拆成无引用的半句
    for sentence in re.split(r"(?<=[。！？\n])", answer):
        s = sentence.strip()
        if not s or len(s) < 10:
            continue
        if any(k in s for k in ("仅供参考", "遵医嘱", "及时就医", "专业诊断")):
            continue
        # 引导句（「……如下：」「包括：」）只承上启下、不含事实，不要求带引用
        if s.endswith(("：", ":", "如下", "包括")):
            continue
        if not re.search(r"\[\d+\]", s):
            return False
    return True


def answer_by_graph(question: str, disease: str, intent_info: dict, timer: Timer,
                    entities: list[str], aliases: list[dict], normalized: str) -> dict | None:
    """图谱优先：意图可答 + 病名在图中 → 参数化 Cypher 直接出答案；否则返回 None 交给向量链路。"""
    if not intent_info.get("graph") or not disease:
        return None
    try:
        with timer.step("cypher"):
            # 词表里的最长病名可能带「病」后缀而图谱用短名（高血压病 vs 高血压），逐个回退
            candidates = []
            for name in [disease, *entities]:
                if name and name not in candidates:
                    candidates.append(name)
            name = next((c for c in candidates if graph.exists(c)), "")
            if not name:
                return None
            data = graph.ask(name, intent_info["intent"])
            sections, table, extra_evidence = [], [], []
            if intent_info["intent"] == intent_mod.INTENT_ASK_CASE:
                row = data["rows"][0] if data["rows"] else {}
                parts = []
                if row.get("desc"):
                    parts.append(f"疾病概述：{row['desc'][:110]}")
                for key, label in (("symptoms", "典型症状"), ("drugs", "常用药物"),
                                   ("checks", "建议检查"), ("prevents", "预防要点")):
                    values = [v for v in row.get(key) or [] if v]
                    if values:
                        # 预防条目是整段长文本，只留前 2 条，否则答案会被撑到上千字
                        if key == "prevents":
                            values = values[:2]
                        parts.append(f"{label}：{'、'.join(values[:12])}")
                if not parts:
                    return None
                answer, section, text = "；".join(parts), "病例摘要", "；".join(parts)
            else:
                values = data["values"][:20]
                if not values:
                    return None
                if intent_info["intent"] == intent_mod.INTENT_ASK_DRUG:
                    # 图谱清单会漏药（偏头痛没收录布洛芬）：用说明书适应症再补几条
                    extra = [d for d in drugs.indicated_by(name) if d not in values]
                    if extra:
                        values = values + extra
                    # 药物类问题出表格：能查到说明书的补规格/用法/来源，查不到的只提一句
                    sections, label_rows, missing = answer_view.drug_sections(values[:15])
                    if label_rows:
                        extra_evidence = answer_view.label_evidence(label_rows)
                        table = answer_view.evidence_table(extra_evidence, label_rows)
                        names = "、".join(r["name"] for r in label_rows[:8])
                        answer = (f"「{name}」的常用药物按公开说明书整理如下（[编号] 对应下方证据片段）："
                                  f"{names} 等。具体规格与用法见表格，用药前请阅读说明书或咨询医师。")
                        if missing:
                            answer += (f"\n注：图谱另收录 {len(missing)} 种药物"
                                       f"（{'、'.join(missing[:5])}）暂无公开说明书，未列入表格。")
                        if extra:
                            answer += (f"\n补充：以下药品说明书适应症明确包含「{name}」，"
                                       f"图谱未收录，已按说明书补入：{'、'.join(extra[:4])}。")
                    else:
                        answer = GRAPH_TEMPLATES[intent_info["intent"]].format(
                            e=name, v="、".join(values))
                else:
                    answer = GRAPH_TEMPLATES[intent_info["intent"]].format(
                        e=name, v="、".join(values))
                section, text = intent_info["intent_cn"], "、".join(values)
            cypher = data["cypher"]
    except Exception as exc:
        # Neo4j 未启动或查询异常时静默降级，不影响向量主链路
        logger.warning("graph_skip %s", exc)
        return None

    timer.fill_zero(("embed", "search", "llm", "verify"))
    answer = f"{answer}\n\n{SAFETY_NOTE}"
    timings = timer.dump()
    if extra_evidence:
        evidence = extra_evidence
    else:
        evidence = [{"n": 1, "title": name, "paragraph": section, "source": "Neo4j 图谱",
                     "section": section, "doc_id": f"graph://{name}", "score": 1.0,
                     "text": text[:300], "source_type": "知识图谱",
                     "publisher": "Neo4j 知识图谱", "url": "", "published": "—",
                     "keywords": [name]}]
    path = f"{name} · [{intent_info.get('intent_cn', '')}] > 图谱 Cypher"
    if not table:
        table = answer_view.table_generic(evidence)
    store.log_qa({"question": redact(question), "status": "ok", "route": "graph",
                  "timings": timings, "entities": entities, "answer": redact(answer)})
    return result(answer, "ok", timings, question, entities, evidence,
                  intent_info=intent_info, source="graph", cypher=cypher,
                  aliases=aliases, normalized=normalized,
                  sections=sections, table=table, path=path)


LABEL_HINTS = {
    "禁忌": "禁忌", "禁用": "禁忌", "慎用": "注意事项", "副作用": "不良反应",
    "不良反应": "不良反应", "相互作用": "药物相互作用", "一起吃": "药物相互作用",
    "同服": "药物相互作用", "配伍": "药物相互作用", "用法": "用法用量",
    "用量": "用法用量", "怎么吃": "用法用量", "规格": "规格", "成分": "成分",
}


def answer_by_label(question: str, normalized: str, entities: list[str], intent_info: dict,
                    timer: Timer, aliases: list[dict]) -> dict | None:
    """药品说明书直答：问句点名药品且问禁忌/用法/相互作用时，直接用说明书原文作答。

    比向量检索更准：说明书是结构化字段，不会把别的药的内容混进来。
    """
    wanted = [sec for kw, sec in LABEL_HINTS.items() if kw in normalized]
    if not wanted:
        return None
    items = drugs.matched([e for e in entities if e])[:3]
    if not items:
        return None

    wanted = list(dict.fromkeys(wanted))[:2]
    lines = []
    for item in items:
        parts = []
        for sec in wanted:
            value = {
                "禁忌": item["contra"],
                "注意事项": item["caution"],
                "不良反应": item["adverse"],
                "药物相互作用": item["interaction"],
                "用法用量": item["usage"],
                "规格": item["spec"],
                "成分": item["component"],
            }.get(sec, "")
            if value:
                parts.append(f"{sec}：{value[:200]}")
        if not parts:
            parts.append(f"适应症：{item['indication'][:160]}")
        lines.append(f"「{item['name']}」（摘自公开说明书）\n" + "\n".join(f"· {p}" for p in parts))
    if not lines:
        return None
    answer = "\n\n".join(lines) + f"\n\n{SAFETY_NOTE}"

    timer.fill_zero(("embed", "search", "llm", "verify"))
    timings = timer.dump()
    evidence = answer_view.label_evidence(items)
    path = f"{'、'.join(i['name'] for i in items)} · [{intent_info.get('intent_cn') or '说明书查询'}] > 说明书原文"
    store.log_qa({"question": redact(question), "status": "ok", "route": "label",
                  "timings": timings, "entities": entities, "answer": redact(answer)})
    return result(answer, "ok", timings, question, entities, evidence,
                  intent_info=intent_info, source="label", path=path,
                  aliases=aliases, normalized=normalized,
                  table=answer_view.evidence_table(evidence, items))


def answer_by_symptom(question: str, normalized: str, entities: list[str], intent_info: dict,
                      timer: Timer, aliases: list[dict]) -> dict | None:
    """症状兜底：问药走 症状→疾病→药物 两跳，问病例走 症状→可能疾病。

    病名能直接命中图谱时轮不到这里（answer_by_graph 已作答）；到了这里说明问句里只有症状。
    """
    intent = intent_info.get("intent")
    if intent not in (intent_mod.INTENT_ASK_DRUG, intent_mod.INTENT_ASK_CASE,
                      intent_mod.INTENT_ASK_POSSIBLE_DISEASE):
        return None
    candidates = [e for e in entities if e]
    if not candidates:
        # 口语症状未必在 78 条实体词典里（小腿抽筋 → 抽筋），直接从图谱症状名里捞
        try:
            candidates = [s for s in graph.symptoms() if s in normalized][:3]
        except Exception:
            candidates = []
    if not candidates:
        return None
    try:
        with timer.step("cypher"):
            # 一次带上问句里全部候选词：词典里混着药品/检查名，图谱查不到自然为空
            data = (graph.symptom_drug(candidates) if intent == intent_mod.INTENT_ASK_DRUG
                    else graph.symptom_disease(candidates))
    except Exception as exc:
        logger.warning("symptom_skip %s", exc)
        return None
    if not data["rows"]:
        return None

    symptom = "、".join(data["rows"][0].get("matched") or candidates)
    sections, table, extra_evidence = [], [], []
    if intent == intent_mod.INTENT_ASK_DRUG:
        lines = [f"「{symptom}」是症状，不能直接对应到某一种药。"
                 "以下疾病可能以它为主要表现（按命中症状数与相关药物条目数排序）："]
        for row in data["rows"]:
            lines.append(f"· {row['disease']}：{'、'.join(row['drugs'])} 等")
        lines.append("同一症状可能对应多种疾病，用药方向差异很大；请先就诊明确诊断，不要自行按症状服药。")
        section = "症状问药（症状→疾病→药物）"
        text = "；".join(f"{r['disease']}：{'、'.join(r['drugs'])}" for r in data["rows"])
        # 症状问药也给结构化表格：按候选疾病分组，组内是该病药物的说明书条目
        sections, label_rows, missing = answer_view.drug_sections_by_disease(data["rows"][:5])
        if label_rows:
            extra_evidence = answer_view.label_evidence(label_rows)
            table = answer_view.evidence_table(extra_evidence, label_rows)
            lines.append("下表按候选疾病列出说明书可查到的药物，编号对应证据片段。")
            if missing:
                lines.append(f"注：另有 {len(missing)} 种药物暂无公开说明书，未列入表格。")
    else:
        names = [row["disease"] for row in data["rows"]]
        lines = []
        # 「头痛」这类词既是症状也是疾病，先说清这层关系，再列可能疾病，避免答成纯症状
        try:
            self_disease = next((c for c in candidates if graph.exists(c)), "")
        except Exception:
            self_disease = ""
        if self_disease and intent == intent_mod.INTENT_ASK_POSSIBLE_DISEASE:
            lines.append(f"「{self_disease}」本身也是一种疾病，并非只是其他疾病的症状表现。")
        lines += [f"「{symptom}」也可能见于以下疾病：{'、'.join(names)}。",
                  "同一症状可由多种疾病引起，请就医明确诊断后再决定处理方式。"]
        section = "症状相关疾病"
        text = "、".join(names)
    answer = "\n".join(lines) + f"\n\n{SAFETY_NOTE}"

    timer.fill_zero(("embed", "search", "llm", "verify"))
    timings = timer.dump()
    if extra_evidence:
        evidence = extra_evidence
    else:
        evidence = [{"n": 1, "title": symptom, "paragraph": section, "source": "Neo4j 图谱",
                     "section": section, "doc_id": f"graph://symptom/{symptom}", "score": 1.0,
                     "text": text[:300], "source_type": "知识图谱",
                     "publisher": "Neo4j 知识图谱", "url": "", "published": "—",
                     "keywords": candidates[:6]}]
    path = f"{symptom} · [{intent_info.get('intent_cn', '')}] > 症状两跳 Cypher"
    if not table:
        table = answer_view.table_generic(evidence)
    store.log_qa({"question": redact(question), "status": "ok", "route": "symptom",
                  "timings": timings, "entities": entities, "answer": redact(answer)})
    return result(answer, "ok", timings, question, entities, evidence,
                  intent_info=intent_info, source="graph", cypher=data["cypher"],
                  aliases=aliases, normalized=normalized, path=path,
                  sections=sections, table=table)


def rag_answer(question: str) -> dict:
    question = (question or "").strip()
    timer = Timer()
    if not question:
        return result(FALLBACKS["clarify"], "clarify", timer.dump(), question,
                      table=answer_view.table_status("clarify", FALLBACKS["clarify"]))

    # 口语别名归一：「拉肚子」→「腹泻」，后续实体/疾病/意图匹配都用归一后的文本
    normalized, aliases = synonyms.normalize(question)

    # 高风险问句先兜底：不检索、不生成，避免把「半瓶安眠药」答成药物起效时间
    if high_risk(normalized):
        logger.info("safety q=%s", question)
        store.log_qa({"question": redact(question), "status": "safety", "timings": timer.dump()})
        return result(FALLBACKS["safety"], "safety", timer.dump(), question,
                      aliases=aliases, normalized=normalized,
                      table=answer_view.table_status("safety", FALLBACKS["safety"]))

    # 长病例切片：病例叙述通常远超单句，按句切段分别编码检索，再按相似度合并去重
    case_chunks = split_case(normalized) if len(normalized) > CASE_SPLIT_THRESHOLD else [normalized]
    entities = match_entities(normalized)
    disease = lexicon.match(normalized)
    intent_info = intent_mod.classify(normalized, disease or (entities[0] if entities else ""))

    def reply(answer, status, evidence=None, chunks=0):
        # 兜底/拦截也带一张状态表，页面不会出现「有回答但没有提炼表」
        table = (answer_view.table_generic(evidence) if status == "ok" and evidence
                 else answer_view.table_status(status, answer))
        return result(answer, status, timer.dump(), question, entities, evidence, chunks,
                      intent_info, aliases=aliases, normalized=normalized, table=table)

    graph_hit = answer_by_graph(question, disease, intent_info, timer, entities, aliases, normalized)
    if graph_hit:
        return graph_hit

    label_hit = answer_by_label(question, normalized, entities, intent_info, timer, aliases)
    if label_hit:
        return label_hit

    symptom_hit = answer_by_symptom(question, normalized, entities, intent_info, timer, aliases)
    if symptom_hit:
        return symptom_hit

    # 高风险问句先兜底：不检索、不生成，避免把「半瓶安眠药」答成药物起效时间
    if high_risk(question):
        logger.info("safety q=%s", question)
        store.log_qa({"question": redact(question), "status": "safety", "timings": timer.dump()})
        return result(FALLBACKS["safety"], "safety", timer.dump(), question)

    # 长病例切片：病例叙述通常远超单句，按句切段分别编码检索，再按相似度合并去重
    case_chunks = split_case(question) if len(question) > CASE_SPLIT_THRESHOLD else [question]
    try:
        with timer.step("embed"):
            vectors = [embed.encode_query(chunk) for chunk in case_chunks]
    except Exception as exc:
        logger.error("embed_failed %s", exc)
        return reply(FALLBACKS["api_error"], "api_error")

    try:
        with timer.step("search"):
            best, degraded = {}, False
            for vector in vectors:
                chunk_hits, chunk_degraded = store.hybrid_search(vector, entities, RAG_TOP_K)
                degraded = degraded or chunk_degraded
                for hit in chunk_hits:
                    old = best.get(hit.id)
                    if old is None or float(hit.score) > float(old.score):
                        best[hit.id] = hit
            hits = sorted(best.values(), key=lambda h: float(h.score), reverse=True)[:RAG_TOP_K]
    except Exception as exc:
        logger.error("search_failed %s", exc)
        return reply(FALLBACKS["empty"], "empty")

    top_score = float(hits[0].score) if hits else 0.0
    if not hits or top_score < RAG_MIN_SCORE:
        logger.info("empty q=%s score=%.3f", question, top_score)
        store.log_qa({"question": redact(question), "status": "empty", "score": top_score,
                      "timings": timer.dump(), "entities": entities})
        return reply(FALLBACKS["empty"], "empty")

    # 落地校验：问句点名了某疾病，检索结果必须真的包含该疾病，否则宁可拒答
    if disease and not any(disease in (h.payload.get("text") or "") for h in hits[:RAG_TOP_N]):
        logger.info("empty_disease q=%s entity=%s score=%.3f", question, disease, top_score)
        store.log_qa({"question": redact(question), "status": "empty", "score": top_score,
                      "timings": timer.dump(), "entities": entities, "disease": disease})
        return reply(FALLBACKS["empty_disease"].format(entity=disease), "empty",
                     chunks=len(case_chunks))

    if not entities and not disease:
        logger.info("clarify q=%s score=%.3f", question, top_score)
        store.log_qa({"question": redact(question), "status": "clarify", "score": top_score,
                      "timings": timer.dump(), "entities": entities})
        return reply(FALLBACKS["clarify"], "clarify")

    top = hits[:RAG_TOP_N]
    try:
        with timer.step("llm"):
            # 未配置在线模型时 generate 内部自动降级为抽取式，不返回「服务不可用」
            answer = generate(question, top)
    except Exception as exc:
        logger.error("llm_api %s", exc)
        store.log_qa({"question": redact(question), "status": "api_error", "score": top_score,
                      "timings": timer.dump(), "entities": entities})
        return reply(FALLBACKS["api_error"], "api_error")

    if SAFETY_NOTE not in answer:
        answer = f"{answer}\n\n{SAFETY_NOTE}"

    with timer.step("verify"):
        citation_ok = citation_coverage_ok(answer, len(top))

    evidence = answer_view.enrich_evidence(top)
    if not citation_ok:
        logger.info("clarify_by_citation q=%s", question)
        store.log_qa({"question": redact(question), "status": "clarify", "score": top_score,
                      "timings": timer.dump(), "entities": entities, "answer": redact(answer)})
        return reply(FALLBACKS["clarify"], "clarify", evidence)

    timings = timer.dump()
    store.log_qa({"question": redact(question), "status": "ok", "score": top_score,
                  "timings": timings, "entities": entities, "answer": redact(answer),
                  "degraded": degraded,
                  "evidence": [{"source": e["source"], "section": e["section"], "score": e["score"]}
                               for e in evidence]})
    anchor = disease or "、".join(entities) or "检索"
    path = f"{anchor} · [{intent_info.get('intent_cn', '')}] > 向量召回证据片段"
    return result(answer, "ok", timings, question, entities, evidence, len(case_chunks),
                  intent_info, path=path, table=answer_view.table_generic(evidence))
