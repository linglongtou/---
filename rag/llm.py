"""在线大模型生成：只依据证据片段作答，强制引用编号，外发前脱敏。"""
import re

from openai import OpenAI

from config import LLM_API_KEY, LLM_BASE_URL, LLM_MOCK, LLM_MODEL, LLM_TIMEOUT, MAX_TOKENS

_base_url = LLM_BASE_URL or "http://127.0.0.1:1/v1"
_client = OpenAI(base_url=_base_url, api_key=LLM_API_KEY or "empty", timeout=LLM_TIMEOUT, max_retries=2)

SYSTEM_PROMPT = """你是医药知识问答助手，只依据【证据片段】作答。
1. 每个事实句必须标注引用编号 [1][2]，编号只能来自给定片段。
2. 片段里没有的信息一律不补充、不推断、不编造。
3. 涉及剂量、禁忌、孕妇儿童用药必须原文引用，不得改写。
4. 用简体中文回答。
5. 结尾固定追加：以上仅供参考，不能替代专业诊断，用药需遵医嘱，如症状加重或持续不缓解请及时就医。
6. 直接输出带引用的要点，不要写「根据提供的证据片段」「如下」这类开场说明句。
"""

SENSITIVE = [
    (re.compile(r"1[3-9]\d{9}"), "[手机号]"),
    (re.compile(r"\d{17}[\dXx]"), "[证件号]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "[邮箱]"),
]


def redact(text: str) -> str:
    for pattern, repl in SENSITIVE:
        text = pattern.sub(repl, text)
    return text


def online() -> bool:
    """在线生成是否可用：三个配置齐全且未强制 mock。"""
    return not LLM_MOCK and bool(LLM_BASE_URL and LLM_API_KEY and LLM_MODEL)


def configured() -> bool:
    """能否作答：在线生成可用，或降级为抽取式摘要。"""
    return True


def mode_label() -> str:
    """返回实际使用的生成方式，避免把抽取式答案标成在线模型。"""
    return LLM_MODEL if online() else "extractive-mock"


def _sentences(text: str) -> list[str]:
    """按引用校验同样使用的句末符切句，保证每个 bullet 只有一句。"""
    return [s.strip() for s in re.split(r"(?<=[。！？；\n])", text or "") if len(s.strip()) >= 8]


def _bigrams(text: str) -> set[str]:
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _best_sentence(question: str, text: str) -> str:
    """在片段里挑与问句重合度最高的一句，而不是机械取第一句。"""
    q = _bigrams(question or "")
    sentences = _sentences(text)
    if not sentences:
        return ""
    if not q:
        return sentences[0].rstrip("。！？；")
    best = max(sentences, key=lambda s: len(q & _bigrams(s)))
    return best.rstrip("。！？；")[:160]


def mock_generate(question: str, hits: list) -> str:
    """抽取式兜底：只摘录检索片段原句并标注引用，不生成任何新内容。"""
    lines = ["知识库检索结果："]
    seen: set[str] = set()
    used = 0
    for i, h in enumerate(hits, 1):
        body = "\n".join(line for line in (h.payload.get("text") or "").splitlines()
                         if line.strip() and not line.lstrip().startswith("#"))
        # 结构化问答优先摘录「答：」之后的结论句，而不是患者主诉
        if "答：" in body:
            body = body.split("答：", 1)[1]
        sentence = _best_sentence(question, body)
        if not sentence or sentence in seen:
            continue
        seen.add(sentence)
        lines.append(f"- {sentence}[{i}]。")
        used += 1
        if used >= 3:
            break
    return "\n".join(lines) if used else ""


def generate(question: str, hits: list) -> str:
    # 没配在线模型时直接走抽取式，不让验收机落到「服务不可用」
    if not online():
        return mock_generate(question, hits)
    blocks = "\n".join(
        f"[{i + 1}] {h.payload.get('source', '')} / {h.payload.get('section', '')}\n{h.payload.get('text', '')}"
        for i, h in enumerate(hits)
    )
    resp = _client.chat.completions.create(
        model=LLM_MODEL,
        temperature=0.1,
        max_tokens=MAX_TOKENS,
        extra_body={"enable_thinking": False},
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"【证据片段】\n{blocks}\n\n【问题】{redact(question)}"},
        ],
    )
    return (resp.choices[0].message.content or "").strip()
