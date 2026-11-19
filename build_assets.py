"""数据资产构建：实体词典、实体表、关系候选表、训练数据集。"""
import json
from datetime import datetime

from pymongo import MongoClient

import config
from schema import (
    FIELD_REL_MAP, INTENT_ASK_CHECK, INTENT_ASK_DRUG, INTENT_ASK_PREVENT, INTENT_ASK_SYMPTOM,
    LABEL_CN, LABELS,
)

TRAIN_TEMPLATE = {"drug": "吃什么药", "symptom": "有哪些症状", "check": "需要做什么检查", "prevent": "怎么预防"}
TRAIN_INTENT = {
    "drug": INTENT_ASK_DRUG, "symptom": INTENT_ASK_SYMPTOM,
    "check": INTENT_ASK_CHECK, "prevent": INTENT_ASK_PREVENT,
}


def _mongo():
    return MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)


def load_clean_records() -> list:
    """同时读取种子语料与自动入库的清洗集合，按疾病名去重。"""
    client = _mongo()
    try:
        db = client[config.MONGO_DB]
        records, seen = [], set()
        for name in ("clean_disease", "clean_kb"):
            for record in db[name].find({}, {"_id": 0}):
                key = (record.get("name") or "").strip()
                if key and key not in seen:
                    seen.add(key)
                    records.append(record)
        return records
    finally:
        client.close()


def build(entity_dict_path=None, force: bool = False) -> dict:
    """四类资产：entity_dict.json / entity_table.json / relation_candidates.json / train_dataset.json"""
    config.ASSET_DIR.mkdir(parents=True, exist_ok=True)
    dict_path = entity_dict_path or config.DICT_PATH
    if dict_path.exists() and not force:
        with dict_path.open("r", encoding="utf-8") as f:
            return json.load(f)

    records = load_clean_records()
    relation_rows = []
    train_samples, sample_keys = [], set()
    # 同一名称可能既是疾病又是症状/药物（如“胸骨裂”与“骨裂”），词典按疾病优先定型，
    # 否则同名症状会压过疾病，实体识别只能命中更短的子串，查询落到错误节点
    entity_types, entity_sources = {}, {}

    def add_entity(name, label, source):
        entity_types.setdefault(name, set()).add(label)
        entity_sources.setdefault(name, source)

    for record in records:
        name = (record.get("name") or "").strip()
        if not name:
            continue
        disease = name.split("（")[0].split("(")[0].strip()
        source = record.get("source", "")
        add_entity(disease, "Disease", source)
        # 括号内的别名也进词典，问句用别名时仍能识别并回溯到主疾病
        if "（" in name or "(" in name:
            alias = name.split("（")[1].split("）")[0] if "（" in name else name.split("(")[1].split(")")[0]
            alias = alias.strip()
            if alias and alias != disease:
                add_entity(alias, "Disease", source)
        for field, (relation, label) in FIELD_REL_MAP.items():
            for value in record.get(field) or []:
                value = str(value).strip()
                if not value:
                    continue
                add_entity(value, label, source)
                relation_rows.append({"disease": disease, "relation": relation, "target": value, "target_label": label})
                if (disease, field) not in sample_keys:
                    sample_keys.add((disease, field))
                    train_samples.append({"question": f"{disease}{TRAIN_TEMPLATE[field]}", "entity": disease,
                                          "intent": TRAIN_INTENT[field]})

    entity_dict, entity_rows = {}, []
    for name, labels in entity_types.items():
        label = "Disease" if "Disease" in labels else sorted(labels)[0]
        entity_dict[name] = {"type": label, "id": name}
        entity_rows.append({"name": name, "label": label, "label_cn": LABEL_CN[label], "source": entity_sources[name]})

    dict_path.parent.mkdir(parents=True, exist_ok=True)
    with dict_path.open("w", encoding="utf-8") as f:
        json.dump(entity_dict, f, ensure_ascii=False, indent=2)
    with (config.ASSET_DIR / "entity_table.json").open("w", encoding="utf-8") as f:
        json.dump(entity_rows, f, ensure_ascii=False, indent=2)
    with (config.ASSET_DIR / "relation_candidates.json").open("w", encoding="utf-8") as f:
        json.dump(relation_rows, f, ensure_ascii=False, indent=2)
    with (config.ASSET_DIR / "train_dataset.json").open("w", encoding="utf-8") as f:
        json.dump(train_samples, f, ensure_ascii=False, indent=2)

    summary = {
        "entities": len(entity_dict),
        "entity_rows": len(entity_rows),
        "relations": len(relation_rows),
        "records": len(records),
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "labels": LABELS,
    }
    with (config.ASSET_DIR / "asset_summary.json").open("w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    return summary


if __name__ == "__main__":
    print(build(force=True))
