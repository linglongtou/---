"""问句 → 向量 → 混合检索 → 在线生成 → 引用校验 → 兜底，输出五段耗时。"""
import contextlib
import logging
import re
import time

from config import (LLM_MOCK, LLM_MODEL, LOG_DIR, RAG_CLARIFY_SCORE, RAG_MIN_SCORE,
                    RAG_TOP_K, RAG_TOP_N)
from rag import embed, lexicon, store
from rag.ingest import ENTITIES
from rag.llm import configured, generate, redact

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
    """分段计时：embed / search / llm / verify + total。"""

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

    def dump(self) -> dict:
        self.steps["total"] = round((time.perf_counter() - self._start) * 1000, 2)
        return dict(self.steps)


def result(answer: str, status: str, timings: dict, question: str = "",
           entities: list | None = None, evidence: list | None = None, chunks: int = 0) -> dict:
    data = {
        "status": status,
        "answer": answer,
        "question": question,
        "entity": entities or [],
        "model": "mock-extractive" if LLM_MOCK else LLM_MODEL,
        "evidence": evidence or [],
        "timings": timings,
        "safety_notice": SAFETY_NOTE,
    }
    if chunks > 1:
        data["case_chunks"] = chunks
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
        if not re.search(r"\[\d+\]", s):
            return False
    return True


def rag_answer(question: str) -> dict:
    question = (question or "").strip()
    timer = Timer()
    if not question:
        return result(FALLBACKS["clarify"], "clarify", timer.dump(), question)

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
        return result(FALLBACKS["api_error"], "api_error", timer.dump(), question)

    entities = match_entities(question)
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
        return result(FALLBACKS["empty"], "empty", timer.dump(), question, entities)

    top_score = float(hits[0].score) if hits else 0.0
    if not hits or top_score < RAG_MIN_SCORE:
        logger.info("empty q=%s score=%.3f", question, top_score)
        store.log_qa({"question": redact(question), "status": "empty", "score": top_score,
                      "timings": timer.dump(), "entities": entities})
        return result(FALLBACKS["empty"], "empty", timer.dump(), question, entities)

    # 落地校验：问句点名了某疾病，检索结果必须真的包含该疾病，否则宁可拒答
    disease = lexicon.match(question)
    if disease and not any(disease in (h.payload.get("text") or "") for h in hits[:RAG_TOP_N]):
        logger.info("empty_disease q=%s entity=%s score=%.3f", question, disease, top_score)
        store.log_qa({"question": redact(question), "status": "empty", "score": top_score,
                      "timings": timer.dump(), "entities": entities, "disease": disease})
        return result(FALLBACKS["empty_disease"].format(entity=disease), "empty",
                      timer.dump(), question, entities, chunks=len(case_chunks))

    if not entities and not disease:
        logger.info("clarify q=%s score=%.3f", question, top_score)
        store.log_qa({"question": redact(question), "status": "clarify", "score": top_score,
                      "timings": timer.dump(), "entities": entities})
        return result(FALLBACKS["clarify"], "clarify", timer.dump(), question, entities)

    if not configured():
        logger.error("llm_not_configured")
        store.log_qa({"question": redact(question), "status": "api_error", "score": top_score,
                      "timings": timer.dump(), "entities": entities})
        return result(FALLBACKS["api_error"], "api_error", timer.dump(), question, entities)

    top = hits[:RAG_TOP_N]
    try:
        with timer.step("llm"):
            answer = generate(question, top)
    except Exception as exc:
        logger.error("llm_api %s", exc)
        store.log_qa({"question": redact(question), "status": "api_error", "score": top_score,
                      "timings": timer.dump(), "entities": entities})
        return result(FALLBACKS["api_error"], "api_error", timer.dump(), question, entities)

    if SAFETY_NOTE not in answer:
        answer = f"{answer}\n\n{SAFETY_NOTE}"

    with timer.step("verify"):
        citation_ok = citation_coverage_ok(answer, len(top))

    evidence = [
        {
            "source": h.payload.get("source", ""),
            "section": h.payload.get("section", ""),
            "doc_id": h.payload.get("doc_id", ""),
            "score": round(float(h.score), 3),
            "text": h.payload.get("text", ""),
        }
        for h in top
    ]
    if not citation_ok:
        logger.info("clarify_by_citation q=%s", question)
        store.log_qa({"question": redact(question), "status": "clarify", "score": top_score,
                      "timings": timer.dump(), "entities": entities, "answer": redact(answer)})
        return result(FALLBACKS["clarify"], "clarify", timer.dump(), question, entities, evidence)

    timings = timer.dump()
    store.log_qa({"question": redact(question), "status": "ok", "score": top_score,
                  "timings": timings, "entities": entities, "answer": redact(answer),
                  "degraded": degraded,
                  "evidence": [{"source": e["source"], "section": e["section"], "score": e["score"]}
                               for e in evidence]})
    return result(answer, "ok", timings, question, entities, evidence, len(case_chunks))
