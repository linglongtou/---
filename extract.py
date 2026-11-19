"""三元组抽取：clean record -> (疾病, 关系, 目标实体) 列表。"""
import re

from schema import FIELD_REL_MAP, REL_ALIAS_OF


def split_name_alias(raw_name: str) -> tuple:
    """「感冒（普通感冒）」-> ("感冒", "普通感冒")。"""
    name = (raw_name or "").strip()
    match = re.match(r"^(.*?)[（(](.*?)[）)]\s*$", name)
    if match:
        return match.group(1).strip(), match.group(2).strip()
    return name, ""


def extract_triples(record: dict) -> list:
    """按字段映射生成三元组，方向统一 Disease -> 目标实体。"""
    name, alias = split_name_alias(record.get("name", ""))
    if not name:
        return []
    triples = []
    if alias:
        triples.append({
            "disease": name,
            "relation": REL_ALIAS_OF,
            "target": alias,
            "target_label": "Disease",
            "source": record.get("source", ""),
        })
    for field, (relation, label) in FIELD_REL_MAP.items():
        for value in record.get(field) or []:
            value = str(value).strip()
            if not value:
                continue
            triples.append({
                "disease": name,
                "relation": relation,
                "target": value,
                "target_label": label,
                "source": record.get("source", ""),
            })
    return triples
