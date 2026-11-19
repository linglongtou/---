"""数据清洗：去 HTML、空白归一、列表标准化，医学语义保护。"""
import html
import re

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_SPLIT_RE = re.compile(r"[,、，;；\s]+")
_SCRIPT_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.I | re.S)
_PREVENT_SPLIT_RE = re.compile(r"[\n\r；;。]+")
_LEAD_NO_RE = re.compile(r"^\s*(\d+[、.．]|[（(]\d+[)）])\s*")

# 医学语义保护：否定、时间、禁忌、剂量
MEDICAL_PATTERNS = {
    "negation": re.compile(r"(不|无|未见|未出现|否认)"),
    "time": re.compile(r"(每日|每天|饭前|饭后|睡前|每周|小时|分钟|天|周|月|年)"),
    "contraindication": re.compile(r"(禁用|慎用|忌用|禁忌)"),
    "dosage": re.compile(r"\d+(\.\d+)?\s*(mg|g|ml|片|粒|袋|支|丸|滴)"),
}


def clean_text(text) -> str:
    """None 保护 -> 去脚本/标签 -> 反转义 -> 空白归一 -> 去首尾空格。"""
    if text is None:
        return ""
    text = str(text)
    text = _SCRIPT_RE.sub(" ", text)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = text.replace("\u3000", " ").replace("\xa0", " ")
    text = _WS_RE.sub(" ", text)
    return text.strip()


def normalize_list(value) -> list:
    """字符串或列表统一为有序、无空值、无重复的列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        items = _SPLIT_RE.split(value)
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = [value]
    items = [clean_text(x) for x in items]
    items = [x for x in items if x]
    return list(dict.fromkeys(items))


def split_prevent(text, limit: int = 5, max_len: int = 100) -> list:
    """预防措施长文本切分为可读条目：按换行/分号/句号切，去编号，限制条数与单条长度。"""
    items = []
    for part in _PREVENT_SPLIT_RE.split(clean_text(text)):
        part = _LEAD_NO_RE.sub("", part).strip()
        if len(part) < 6:
            continue
        items.append(part[:max_len])
        if len(items) >= limit:
            break
    return items


def clean_record(record: dict) -> dict:
    """单条疾病记录标准化；保留 name/desc/source/url 等语义字段。"""
    out = dict(record or {})
    out["name"] = clean_text(out.get("name"))
    out["desc"] = clean_text(out.get("desc"))
    out["source"] = clean_text(out.get("source"))
    out["url"] = clean_text(out.get("url"))
    out["date"] = clean_text(out.get("date"))
    for field in ("symptom", "drug", "check", "prevent"):
        out[field] = normalize_list(out.get(field))
    return out


def medical_semantics_kept(raw: str, cleaned: str) -> bool:
    """抽样自检：原文里的否定/时间/禁忌/剂量在清洗后不应丢失。"""
    raw = raw or ""
    cleaned = cleaned or ""
    for pattern in MEDICAL_PATTERNS.values():
        for hit in pattern.findall(raw):
            token = hit if isinstance(hit, str) else hit[0]
            if token and token not in cleaned:
                return False
    return True
