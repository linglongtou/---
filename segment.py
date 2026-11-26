"""中文分词：双向最大匹配 + 启发式选择，供实体识别与关系抽取使用。"""
import json
from pathlib import Path

import config


def load_dict(path=None) -> dict:
    """词典格式：{"感冒": {"type": "Disease"}, ...}，兼容纯列表。"""
    path = Path(path or config.DICT_PATH)
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return {str(k): {"type": "UNKNOWN"} for k in data}
    return data


def build_words(entity_dict: dict) -> tuple:
    words = set(entity_dict.keys())
    # 疾病/药物等复合词拆分出的常见医学词，保证分词可解释
    words.update({"感冒", "感冒药", "药物", "治疗", "症状", "检查", "预防", "用药"})
    words = {w for w in words if w}
    max_len = max((len(w) for w in words), default=1)
    return words, max_len


def forward_match(sentence: str, words: set, max_len: int) -> list:
    """从最大窗口到 1 依次尝试，命中即整体切出，未命中按单字切分。"""
    result, i = [], 0
    while i < len(sentence):
        matched = None
        for size in range(min(max_len, len(sentence) - i), 0, -1):
            piece = sentence[i:i + size]
            if piece in words:
                matched = piece
                break
        if matched:
            result.append(matched)
            i += len(matched)
        else:
            result.append(sentence[i])
            i += 1
    return result


def backward_match(sentence: str, words: set, max_len: int) -> list:
    """从右向左扫描，结果保持原顺序。"""
    result, i = [], len(sentence)
    while i > 0:
        matched = None
        for size in range(min(max_len, i), 0, -1):
            piece = sentence[i - size:i]
            if piece in words:
                matched = piece
                break
        if matched:
            result.insert(0, matched)
            i -= len(matched)
        else:
            result.insert(0, sentence[i - 1])
            i -= 1
    return result


def select_best(forward: list, backward: list) -> list:
    """启发式：词数更少优先；词数相同则单字词更少优先；再相同取前向。"""

    def score(tokens):
        return (len(tokens), sum(1 for t in tokens if len(t) == 1))

    return forward if score(forward) <= score(backward) else backward


def segment(sentence: str, words: set = None, max_len: int = None) -> list:
    if not sentence:
        return []
    if words is None:
        words, max_len = build_words(load_dict())
    forward = forward_match(sentence, words, max_len)
    backward = backward_match(sentence, words, max_len)
    return select_best(forward, backward)


def tokenize(sentence: str) -> list:
    """对外统一入口，保留标点，便于 NER 对齐。"""
    return segment(sentence)
