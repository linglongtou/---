"""意图分类：规则关键词优先（图谱路由用），未命中返回 unknown 交给向量链路。"""

INTENT_ASK_DRUG = "ask_drug"
INTENT_ASK_SYMPTOM = "ask_symptom"
INTENT_ASK_CHECK = "ask_check"
INTENT_ASK_PREVENT = "ask_prevent"
INTENT_ASK_PLAN = "ask_plan"
INTENT_ASK_CYCLE = "ask_cycle"
INTENT_ASK_CASE = "ask_case"
INTENT_ASK_INTERACTION = "ask_interaction"
INTENT_ASK_POSSIBLE_DISEASE = "ask_possible_disease"
INTENT_ASK_COMPLICATION = "ask_complication"
INTENT_UNKNOWN = "unknown"

# 图谱能回答的意图
GRAPH_INTENTS = [INTENT_ASK_DRUG, INTENT_ASK_SYMPTOM, INTENT_ASK_CHECK,
                 INTENT_ASK_PREVENT, INTENT_ASK_PLAN, INTENT_ASK_CYCLE, INTENT_ASK_CASE]

INTENT_CN = {
    INTENT_ASK_DRUG: "推荐药物",
    INTENT_ASK_SYMPTOM: "症状表现",
    INTENT_ASK_CHECK: "相关检查",
    INTENT_ASK_PREVENT: "预防措施",
    INTENT_ASK_PLAN: "治疗方案",
    INTENT_ASK_CYCLE: "治疗周期",
    INTENT_ASK_CASE: "病例摘要",
    INTENT_ASK_INTERACTION: "药物相互作用",
    INTENT_ASK_POSSIBLE_DISEASE: "可能疾病",
    INTENT_ASK_COMPLICATION: "并发症",
    INTENT_UNKNOWN: "未知意图",
}

# 顺序即优先级：病例关键词最先，避免「高血压病例」被判成别的意图
RULES = [
    (INTENT_ASK_CASE, ["病例", "病历", "病案", "案例", "怎么办", "咋办", "怎么处理"]),
    (INTENT_ASK_DRUG, ["吃什么药", "用什么药", "吃啥药", "吃什么", "能吃什么", "用药", "药物", "药品",
                       "哪些药", "什么药", "降压药", "降糖药", "降脂药", "止痛药", "退烧药",
                       "消炎药", "抗生素"]),
    (INTENT_ASK_SYMPTOM, ["症状", "表现", "有哪些不适", "什么感觉", "不适"]),
    (INTENT_ASK_CHECK, ["检查", "化验", "检测", "查什么", "检查项目"]),
    (INTENT_ASK_PREVENT, ["预防", "避免", "防止", "怎么防"]),
    (INTENT_ASK_PLAN, ["治疗方案", "怎么治", "如何治疗", "治疗办法"]),
    (INTENT_ASK_CYCLE, ["治疗周期", "多久能好", "多长时间", "疗程"]),
    (INTENT_ASK_INTERACTION, ["相互作用", "同服", "一起吃", "配伍"]),
    (INTENT_ASK_POSSIBLE_DISEASE, ["可能是什么病", "是什么病", "可能得什么"]),
    (INTENT_ASK_COMPLICATION, ["并发症", "会引发什么"]),
]


def classify(text: str, entity: str = "") -> dict:
    """规则匹配意图；返回 intent / 中文名 / 是否图谱可答。"""
    probe = text.replace(entity, "") if entity else text
    for intent, keywords in RULES:
        haystack = text if intent == INTENT_ASK_CASE else probe
        for kw in keywords:
            if kw in haystack:
                return {"intent": intent, "intent_cn": INTENT_CN[intent],
                        "source": "rule", "graph": intent in GRAPH_INTENTS}
    return {"intent": INTENT_UNKNOWN, "intent_cn": INTENT_CN[INTENT_UNKNOWN],
            "source": "none", "graph": False}
