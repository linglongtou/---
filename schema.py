"""Schema 与命名常量：实体标签、关系名、字段名、意图模板的唯一来源。"""

# ---------- 实体标签 ----------
LABEL_DISEASE = "Disease"
LABEL_DRUG = "Drug"
LABEL_SYMPTOM = "Symptom"
LABEL_CHECK = "Check"
LABEL_PREVENT = "Prevent"

LABELS = [LABEL_DISEASE, LABEL_DRUG, LABEL_SYMPTOM, LABEL_CHECK, LABEL_PREVENT]
LABEL_CN = {
    LABEL_DISEASE: "疾病",
    LABEL_DRUG: "药品",
    LABEL_SYMPTOM: "症状",
    LABEL_CHECK: "检查",
    LABEL_PREVENT: "预防",
}

# ---------- 关系名 ----------
REL_HAS_DRUG = "HAS_DRUG"
REL_HAS_SYMPTOM = "HAS_SYMPTOM"
REL_NEED_CHECK = "NEED_CHECK"
REL_PREVENTS = "PREVENTS"
REL_ALIAS_OF = "ALIAS_OF"

RELATIONS = [REL_HAS_DRUG, REL_HAS_SYMPTOM, REL_NEED_CHECK, REL_PREVENTS, REL_ALIAS_OF]

# 字段 -> (关系名, 目标标签)，方向统一 Disease -> 目标实体
FIELD_REL_MAP = {
    "drug": (REL_HAS_DRUG, LABEL_DRUG),
    "symptom": (REL_HAS_SYMPTOM, LABEL_SYMPTOM),
    "check": (REL_NEED_CHECK, LABEL_CHECK),
    "prevent": (REL_PREVENTS, LABEL_PREVENT),
}

# ---------- 属性字段 ----------
PROP_NAME = "name"
PROP_ALIAS = "alias"
PROP_DESC = "desc"
PROP_TYPE = "type"
PROP_SOURCE = "source"

# ---------- 意图（9 类问句） ----------
INTENT_ASK_DRUG = "ask_drug"
INTENT_ASK_SYMPTOM = "ask_symptom"
INTENT_ASK_CHECK = "ask_check"
INTENT_ASK_PREVENT = "ask_prevent"
INTENT_ASK_PLAN = "ask_plan"
INTENT_ASK_CYCLE = "ask_cycle"
INTENT_ASK_INTERACTION = "ask_interaction"
INTENT_ASK_POSSIBLE_DISEASE = "ask_possible_disease"
INTENT_ASK_COMPLICATION = "ask_complication"
INTENT_ASK_CASE = "ask_case"
INTENT_UNKNOWN = "unknown"

SUPPORTED_INTENTS = [
    INTENT_ASK_DRUG, INTENT_ASK_SYMPTOM, INTENT_ASK_CHECK, INTENT_ASK_PREVENT,
    INTENT_ASK_PLAN, INTENT_ASK_CYCLE, INTENT_ASK_POSSIBLE_DISEASE, INTENT_ASK_CASE,
]
PENDING_INTENTS = [
    INTENT_ASK_INTERACTION,
    INTENT_ASK_COMPLICATION,
]

# 直接读疾病属性的意图：字段名 -> 答案里的说法
PROP_QUERY = {
    INTENT_ASK_PLAN: ("cure_way", "治疗方案"),
    INTENT_ASK_CYCLE: ("cure_lasttime", "治疗周期"),
}

INTENT_CN = {
    INTENT_ASK_DRUG: "推荐药物",
    INTENT_ASK_SYMPTOM: "症状表现",
    INTENT_ASK_CHECK: "相关检查",
    INTENT_ASK_PREVENT: "预防措施",
    INTENT_ASK_PLAN: "治疗方案",
    INTENT_ASK_CYCLE: "治疗周期",
    INTENT_ASK_INTERACTION: "药物相互作用",
    INTENT_ASK_POSSIBLE_DISEASE: "可能疾病",
    INTENT_ASK_COMPLICATION: "并发症",
    INTENT_ASK_CASE: "病例摘要",
    INTENT_UNKNOWN: "未知意图",
}

# 意图 -> 查询模板配置（第一版只实现 4 类）
INTENT_QUERY = {
    INTENT_ASK_DRUG: {"relation": REL_HAS_DRUG, "target_label": LABEL_DRUG, "slot": "drug", "cn": "药品"},
    INTENT_ASK_SYMPTOM: {"relation": REL_HAS_SYMPTOM, "target_label": LABEL_SYMPTOM, "slot": "symptom", "cn": "症状"},
    INTENT_ASK_CHECK: {"relation": REL_NEED_CHECK, "target_label": LABEL_CHECK, "slot": "check", "cn": "检查项目"},
    INTENT_ASK_PREVENT: {"relation": REL_PREVENTS, "target_label": LABEL_PREVENT, "slot": "prevent", "cn": "预防措施"},
}

# 待扩展意图的扩展路径（题库回归表需明确标注，不能静默缺失）
PENDING_INTENT_PLAN = {
    INTENT_ASK_PLAN: "疾病节点新增 plan 属性（治疗方案）",
    INTENT_ASK_CYCLE: "疾病节点新增 cycle 属性（治疗周期）",
    INTENT_ASK_INTERACTION: "新增 Drug-Drug 关系与禁忌属性",
    INTENT_ASK_POSSIBLE_DISEASE: "反向查询 Symptom->Disease 多跳路径",
    INTENT_ASK_COMPLICATION: "新增 Disease-并发症 关系与多跳路径",
}

# 答案模板（模板生成，不调用大模型）
ANSWER_TEMPLATES = {
    INTENT_ASK_DRUG: "关于「{entity}」，知识图谱中记录的常用药物有：{values}。{tail}",
    INTENT_ASK_SYMPTOM: "「{entity}」的常见症状包括：{values}。{tail}",
    INTENT_ASK_CHECK: "针对「{entity}」，通常需要做的检查有：{values}。{tail}",
    INTENT_ASK_PREVENT: "预防「{entity}」的常见措施包括：{values}。{tail}",
    INTENT_ASK_PLAN: "关于「{entity}」，知识图谱中记录的治疗方案为：{values}。{tail}",
    INTENT_ASK_CYCLE: "「{entity}」的常见治疗周期约为：{values}。{tail}",
    INTENT_ASK_POSSIBLE_DISEASE: "与「{entity}」相关的可能疾病包括：{values}。{tail}",
}

SAFETY_TIP = "以上信息仅供参考，用药请遵医嘱；如症状加重或持续不缓解，请及时就医。"
SAFETY_TAIL = "以上信息仅供参考，不能替代专业医生的诊断与治疗。"

FALLBACK_EMPTY = "抱歉，未查询到与「{entity}」相关的信息，暂时无法给出结论。"
FALLBACK_CLARIFY = "为了更准确地回答，请补充信息，例如具体症状、病程、年龄，或确认疾病名称是否为「{entity}」。"
FALLBACK_SAFETY = "该问题可能涉及较高健康风险（如孕产妇、婴幼儿、急重症或用药禁忌），建议您立即就医，由专业医生评估，不要自行用药。"
FALLBACK_UNSUPPORTED = "「{entity}」的这类问题（{intent_cn}）属于当前版本待扩展问句：{path}。第一版已支持推荐药物、症状表现、相关检查、预防措施四类问句。"
FALLBACK_UNKNOWN = "抱歉，我暂时无法判断该问题的类型。可以尝试询问：某种疾病吃什么药、有哪些症状、需要做什么检查、如何预防。"
FALLBACK_EMPTY_NO_ENTITY = "抱歉，未识别到疾病实体，暂时无法给出结论。请使用具体疾病名称提问，例如「风热感冒吃什么药」。"

# 无条件触发就医提示：孕产妇/婴幼儿/急症词，即使同时命中病名也先安全提示
ALWAYS_RISK = [
    "孕妇", "怀孕", "孕期", "哺乳", "婴儿", "新生儿", "自杀", "中毒",
    "误服", "半瓶", "过量", "吐血", "咯血", "咳血", "大出血", "便血", "黑便",
    "昏迷", "抽搐", "休克", "窒息", "心跳骤停", "晕倒", "叫不醒", "意识丧失",
    "高热", "高烧不退", "呼吸困难", "昏迷不醒",
]

# 普通症状词：单独出现按正常问句回答，只有搭配限定词才升级为高风险
CONDITIONAL_RISK = ["胸痛", "胸闷", "心慌", "气短", "心悸", "剧痛", "剧烈头痛", "喘不上气"]

RISK_QUALIFIERS = [
    "孕妇", "怀孕", "孕期", "哺乳", "婴儿", "新生儿", "儿童", "小孩", "幼儿", "老人",
    "突然", "骤然", "剧烈", "持续", "加重", "不缓解", "不能缓解", "昏迷", "高热",
    "高烧", "急诊", "急救", "大出血",
]

# 兼容旧引用
HIGH_RISK_PATTERNS = ALWAYS_RISK

# 无论是否为病名都必须先给就医提示的急症词（例如「吐血」本身也是图谱疾病节点）
STRICT_RISK = [
    "吐血", "咯血", "咳血", "大出血", "晕倒", "叫不醒", "意识丧失",
    "误服", "半瓶", "自杀", "心跳骤停", "窒息", "昏迷", "休克", "高热",
]

# 题库回归通过线
QUESTION_PASS_RATE = 0.95
