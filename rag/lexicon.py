"""疾病名词表：问句侧最长匹配，用于「检索结果必须属于所问疾病」的落地校验。"""
import json
import logging

from config import BASE_DIR

logger = logging.getLogger("rag.lexicon")

LEXICON_PATH = BASE_DIR / "resource" / "dict" / "disease_lexicon.json"
_NAMES: list[str] = []


def _load() -> list[str]:
    global _NAMES
    if _NAMES:
        return _NAMES
    try:
        _NAMES = json.loads(LEXICON_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("disease lexicon unavailable: %s", exc)
        _NAMES = []
    return _NAMES


def match(question: str) -> str:
    """返回问句中出现的最长疾病名；没有则返回空串。"""
    text = question or ""
    best = ""
    for name in _load():
        if name and len(name) > len(best) and name in text:
            best = name
    return best
