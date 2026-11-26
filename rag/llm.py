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


def configured() -> bool:
    return LLM_MOCK or bool(LLM_BASE_URL and LLM_API_KEY and LLM_MODEL)


def _first_sentence(text: str) -> str:
    # 引用校验把 。！？；\n 都当句末，抽取时同样切开，保证每个 bullet 只有一句、只挂一个引用
    parts = [s.strip() for s in re.split(r"(?<=[。！？；\n])", text or "")]
    for part in parts:
        if len(part) >= 10:
            return part.rstrip("。！？；")
    return ""


def mock_generate(hits: list) -> str:
    """抽取式兜底：只摘录检索片段原句并标注引用，不生成任何新内容。"""
    lines = ["知识库检索结果："]
    used = 0
    for i, h in enumerate(hits, 1):
        body = "\n".join(line for line in (h.payload.get("text") or "").splitlines()
                         if line.strip() and not line.lstrip().startswith("#"))
        # 结构化问答优先摘录「答：」之后的结论句，而不是患者主诉
        if "答：" in body:
            body = body.split("答：", 1)[1]
        sentence = _first_sentence(body)
        if not sentence:
            continue
        lines.append(f"- {sentence}[{i}]。")
        used += 1
        if used >= 3:
            break
    return "\n".join(lines) if used else ""


def generate(question: str, hits: list) -> str:
    if LLM_MOCK:
        return mock_generate(hits)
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
