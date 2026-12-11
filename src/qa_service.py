"""在线问答服务：预处理 -> 实体识别 -> 意图分类 -> 参数化 Cypher -> 模板答案 + 4 级兜底。"""
import json
import logging
import time
from datetime import datetime

from neo4j import GraphDatabase
from pymongo import MongoClient

import config
import schema
import synonyms
from clean import clean_text, split_prevent
from segment import build_words, load_dict

logger = logging.getLogger("qa_service")


def _file_logger(name: str, filename: str) -> logging.Logger:
    """四类排查日志：preprocess / ner / cls / query，各自独立文件。"""
    lg = logging.getLogger(name)
    if not lg.handlers:
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(config.LOG_DIR / filename, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        lg.addHandler(handler)
        lg.setLevel(logging.INFO)
    return lg


pre_log = _file_logger("qa.preprocess", "preprocess.log")
ner_log = _file_logger("qa.ner", "ner.log")
cls_log = _file_logger("qa.cls", "cls.log")
query_log = _file_logger("qa.query", "query.log")

# 会话记忆：chat_sessions 每会话只保留最近 5 轮
SESSION_KEEP = 5
# 追问句的虚词与意图词：剔除后若几乎不剩实词，说明本轮是在追问上一轮，可继承实体
FOLLOW_UP_FILLER = ("那", "那么", "它", "这个", "这种", "该病", "这病", "还要", "还需要",
                    "要不要", "需不需要", "能不能", "怎么办", "注意", "还有", "呢", "的", "了",
                    "吗", "啊", "呀", "什么", "哪些", "怎么", "如何", "需要", "应该", "可以",
                    "要", "做", "该", "还", "会", "能", "是", "都", "有", "我", "你", "再", "又",
                    "？", "?", "，", ",", "。", "、", " ")

INTENT_KEYWORDS = [
    (schema.INTENT_ASK_CASE, ["病例", "病历", "病案", "案例", "怎么办", "咋办", "怎么处理"]),
    (schema.INTENT_ASK_DRUG, ["吃什么药", "用什么药", "吃啥药", "能不能吃", "能吃什么", "用药", "药物", "药品", "推荐药", "吃什么"]),
    (schema.INTENT_ASK_SYMPTOM, ["症状", "表现", "有哪些不适", "什么感觉", "不适"]),
    (schema.INTENT_ASK_CHECK, ["检查", "化验", "检测", "做什么查", "查什么", "检查项目"]),
    (schema.INTENT_ASK_PREVENT, ["预防", "避免", "防止", "怎么防"]),
    (schema.INTENT_ASK_INTERACTION, ["相互作用", "同服", "一起吃", "配伍"]),
    (schema.INTENT_ASK_POSSIBLE_DISEASE, ["可能是什么病", "可能是什么疾病", "是什么病", "是什么疾病",
                                          "什么病", "什么疾病", "可能得什么", "是什么原因", "什么原因"]),
    (schema.INTENT_ASK_COMPLICATION, ["并发症", "会引发什么"]),
    (schema.INTENT_ASK_PLAN, ["治疗方案", "怎么治", "如何治疗", "治疗办法", "治疗方法"]),
    (schema.INTENT_ASK_CYCLE, ["治疗周期", "治疗多久", "治多久", "多久能好", "多久治好", "多长时间", "疗程", "恢复时间"]),
]

# 题库扩到数万条后，回归默认按意图分层抽样，避免单次验证耗时过长
REGRESS_SAMPLE = 400


def _case_has_content(row: dict) -> bool:
    """病例节点是否带有可用内容（ICD-10 补充节点只有名称，需跳过）。"""
    return bool((row.get("desc") or "").strip() or row.get("prevent")
                or [x for x in (row.get("drugs") or []) if x]
                or [x for x in (row.get("symptoms") or []) if x]
                or [x for x in (row.get("checks") or []) if x])


class MedicalQA:
    def __init__(self):
        self.entity_dict = load_dict()
        self.words, self.max_len = build_words(self.entity_dict)
        self.sorted_entities = sorted(self.entity_dict.items(), key=lambda x: len(x[0]), reverse=True)
        self.dict_mtime = config.DICT_PATH.stat().st_mtime if config.DICT_PATH.exists() else 0.0
        self.driver = GraphDatabase.driver(config.NEO4J_URI, auth=(config.NEO4J_USER, config.NEO4J_PASSWORD))
        self.mongo = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)
        self.intent_model, self.ner_model, self.vocab, self.intent_labels, self.ner_tags = self._load_models()

    def _refresh_dict(self):
        """自动入库会重建词典，这里按 mtime 热加载，避免重启服务。"""
        try:
            mtime = config.DICT_PATH.stat().st_mtime
        except OSError:
            return
        if mtime == self.dict_mtime:
            return
        self.entity_dict = load_dict()
        self.words, self.max_len = build_words(self.entity_dict)
        self.sorted_entities = sorted(self.entity_dict.items(), key=lambda x: len(x[0]), reverse=True)
        self.dict_mtime = mtime
        logger.info("entity dict reloaded: %s entries", len(self.entity_dict))

    # ---------- 模型（可选，缺失时自动退回词典 / 规则） ----------
    def _load_models(self):
        vocab_path = config.MODEL_DIR / "vocab.json"
        intent_path = config.MODEL_DIR / "intent_best.pt"
        ner_path = config.MODEL_DIR / "ner_best.pt"
        if not (vocab_path.exists() and intent_path.exists()):
            return None, None, {}, [], []
        try:
            import torch
            from train import BiLSTM_NER, TextCNN

            with vocab_path.open("r", encoding="utf-8") as f:
                vocab = json.load(f)
            with (config.MODEL_DIR / "intent_labels.json").open("r", encoding="utf-8") as f:
                intent_labels = json.load(f)
            intent_model = TextCNN(len(vocab), 64, len(intent_labels))
            intent_model.load_state_dict(torch.load(intent_path, map_location="cpu", weights_only=True))
            intent_model.eval()
            ner_model, ner_tags = None, []
            if ner_path.exists():
                with (config.MODEL_DIR / "ner_tags.json").open("r", encoding="utf-8") as f:
                    ner_tags = json.load(f)
                ner_model = BiLSTM_NER(len(vocab), 64, 128, len(ner_tags))
                ner_model.load_state_dict(torch.load(ner_path, map_location="cpu", weights_only=True))
                ner_model.eval()
            logger.info("models loaded: intent=%s ner=%s", bool(intent_model), bool(ner_model))
            return intent_model, ner_model, vocab, intent_labels, ner_tags
        except Exception as exc:
            logger.warning("model load failed, fallback to rules: %s", exc)
            return None, None, {}, [], []

    # ---------- 1. 预处理 ----------
    def preprocess(self, question: str) -> str:
        text = clean_text(question)
        text = text.replace("？", "?").replace("，", ",")
        text = text.strip()
        if len(text) < 2:
            pre_log.warning("too_short raw=%r cleaned=%r", question, text)
        elif not any("\u4e00" <= ch <= "\u9fff" for ch in text):
            pre_log.warning("no_chinese raw=%r", question)
        return text

    # ---------- 2. 实体识别（词典最长匹配为主，BiLSTM 兜底） ----------
    def ner(self, text: str) -> dict:
        self._refresh_dict()
        # 词典扩大到数万实体后，同一问句可能同时命中症状/药物与疾病，优先按疾病作答
        disease_hit = other_hit = None
        for entity, info in self.sorted_entities:
            if not entity or entity not in text:
                continue
            hit = {"text": entity, "type": info.get("type", "UNKNOWN"), "id": info.get("id", entity), "source": "dict"}
            if info.get("type") == schema.LABEL_DISEASE:
                if disease_hit is None or len(entity) > len(disease_hit["text"]):
                    disease_hit = hit
            elif other_hit is None or len(entity) > len(other_hit["text"]):
                other_hit = hit
        best = disease_hit or other_hit
        if best:
            best["confidence"] = round(min(0.99, 0.94 + 0.01 * len(best["text"])), 2)
            return best
        # 词典收录的是完整剂型名（布洛芬缓释胶囊），口语只说「布洛芬」时用图谱做一次模糊补全
        hit = self._ner_by_graph(text)
        if hit:
            return hit
        if self.ner_model is not None:
            hit = self._ner_by_model(text)
            if hit:
                return hit
        ner_log.info("miss text=%r", text)
        return {"text": "", "type": "UNKNOWN", "id": None, "source": "none", "confidence": 0.0}

    def _ner_by_graph(self, text: str):
        """短问句里只出现药品通用名时，回图谱找包含该词的规范节点名。"""
        q = text.strip(" ?,.，。！!")
        if len(q) < 3 or any(ch in q for ch in "，。？！,?!"):
            return None
        cypher = ("MATCH (g:Drug) WHERE g.name CONTAINS $q "
                  "RETURN g.name AS name ORDER BY size(g.name) LIMIT 1")
        try:
            with self.driver.session() as session:
                row = session.run(cypher, q=q).single()
                # 「布洛芬是什么药」只有前缀是药名，退一步用与药品名的最长公共前缀再查
                if not row:
                    probe = self._drug_prefix(q)
                    row = session.run(cypher, q=probe).single() if probe else None
        except Exception as exc:
            logger.warning("graph ner failed: %s", exc)
            return None
        if not row:
            return None
        return {"text": row["name"], "type": schema.LABEL_DRUG, "id": row["name"],
                "source": "graph", "confidence": 0.92}

    def _drug_prefix(self, text: str) -> str:
        """在图谱药品名里找与问句相同的最长公共前缀（至少 3 字），用于「布洛芬是什么药」。"""
        if not hasattr(self, "_drug_names"):
            cypher = "MATCH (g:Drug) RETURN g.name AS name"
            with self.driver.session() as session:
                self._drug_names = [r["name"] for r in session.run(cypher).data() if r.get("name")]
        best = ""
        for name in self._drug_names:
            n = 0
            while n < min(len(name), len(text)) and name[n] == text[n]:
                n += 1
            if n >= 3 and n > len(best):
                best = text[:n]
        return best

    def _ner_by_model(self, text: str):
        try:
            import torch

            ids = [self.vocab.get(ch, self.vocab.get("<UNK>", 1)) for ch in text][: config.MAX_SEQ_LEN]
            if not ids:
                return None
            x = torch.tensor([ids], dtype=torch.long)
            with torch.no_grad():
                pred = self.ner_model(x).argmax(-1)[0].tolist()
            span, spans = [], []
            for ch, tag_id in zip(text, pred):
                tag = self.ner_tags[tag_id]
                if tag.startswith("B-"):
                    if span:
                        spans.append(span)
                    span = [(ch, tag[2:])]
                elif tag.startswith("I-") and span:
                    span.append((ch, tag[2:]))
                else:
                    if span:
                        spans.append(span)
                    span = []
            if span:
                spans.append(span)
            if not spans:
                return None
            chars, label = max(spans, key=len), ""
            if chars:
                label = chars[0][1]
            entity = "".join(c for c, _ in chars)
            # 模型会对整句输出长 span（幻觉实体），过长、占问句大半或含疑问词的一律丢弃
            too_long = len(entity) >= max(6, int(len(text) * 0.6))
            if not entity or len(entity) > 12 or entity == text or too_long:
                return None
            if any(w in entity for w in ("怎么", "如何", "什么", "吗", "呢", "请问")):
                return None
            return {"text": entity, "type": label, "id": entity, "source": "bilstm", "confidence": 0.90}
        except Exception as exc:
            logger.warning("ner model failed: %s", exc)
            return None

    # ---------- 3. 意图分类（规则高精度优先，TextCNN 兜底） ----------
    def classify(self, text: str, entity_text: str = "") -> dict:
        # 疾病名本身可能含“药物/中毒/儿童”等词，规则匹配先剔除实体避免误判意图
        probe = text.replace(entity_text, "") if entity_text else text
        rule_intent, rule_conf = schema.INTENT_UNKNOWN, 0.0
        for intent, keywords in INTENT_KEYWORDS:
            # “病例”类关键词跨在病名尾部（高血压病 + 例），必须用原文匹配，不能剔除实体
            haystack = text if intent == schema.INTENT_ASK_CASE else probe
            for kw in keywords:
                if kw in haystack:
                    rule_intent, rule_conf = intent, 0.96
                    break
            if rule_intent != schema.INTENT_UNKNOWN:
                break

        model_intent, model_conf = self._classify_by_model(text)

        if rule_intent in schema.SUPPORTED_INTENTS:
            return {"intent": rule_intent, "confidence": rule_conf, "source": "rule"}
        if rule_intent in schema.PENDING_INTENTS:
            return {"intent": rule_intent, "confidence": rule_conf, "source": "rule"}
        if model_intent and model_conf >= config.INTENT_CONF_THRESHOLD:
            return {"intent": model_intent, "confidence": model_conf, "source": "textcnn"}
        if rule_intent != schema.INTENT_UNKNOWN:
            return {"intent": rule_intent, "confidence": rule_conf, "source": "rule"}
        cls_log.info("unknown text=%r model=%s/%.3f", text, model_intent, model_conf)
        return {"intent": schema.INTENT_UNKNOWN, "confidence": 0.0, "source": "none"}

    def _classify_by_model(self, text: str):
        if self.intent_model is None:
            return None, 0.0
        try:
            import torch

            ids = [self.vocab.get(ch, self.vocab.get("<UNK>", 1)) for ch in text][: config.MAX_SEQ_LEN]
            ids += [self.vocab.get("<PAD>", 0)] * (config.MAX_SEQ_LEN - len(ids))
            x = torch.tensor([ids], dtype=torch.long)
            with torch.no_grad():
                prob = torch.softmax(self.intent_model(x), dim=-1)[0]
            index = int(prob.argmax())
            return self.intent_labels[index], round(float(prob[index]), 4)
        except Exception as exc:
            logger.warning("intent model failed: %s", exc)
            return None, 0.0

    # ---------- 4. 参数化 Cypher 查询 ----------
    def query(self, entity: str, intent: str) -> dict:
        if intent == schema.INTENT_ASK_PREVENT:
            return self._query_prevent(entity)
        if intent in schema.PROP_QUERY:
            return self._query_prop(entity, *schema.PROP_QUERY[intent])
        if intent == schema.INTENT_ASK_POSSIBLE_DISEASE:
            return self._query_possible_disease(entity)
        spec = schema.INTENT_QUERY[intent]
        relation, label = spec["relation"], spec["target_label"]
        cypher = (
            f"MATCH (d:Disease {{name: $name}})-[r:{relation}]->(m:{label}) "
            "RETURN m.name AS value, m.source AS source ORDER BY m.name LIMIT 50"
        )
        with self.driver.session() as session:
            canonical = entity
            rows = session.run(cypher, name=canonical).data()
            if not rows:
                alias_row = session.run(
                    "MATCH (d:Disease)-[:ALIAS_OF]->(a:Disease {name: $name}) RETURN d.name AS canonical LIMIT 1",
                    name=entity,
                ).single()
                if alias_row:
                    canonical = alias_row["canonical"]
                    rows = session.run(cypher, name=canonical).data()
        if not rows:
            query_log.info("empty entity=%r intent=%s cypher=%s", canonical, intent, cypher)
        return {
            "canonical": canonical,
            "rows": rows,
            "cypher": cypher,
            "paths": [f"{canonical}-[:{relation}]->{r['value']}" for r in rows if r.get("value")],
        }

    def _query_prevent(self, entity: str) -> dict:
        """预防措施以长文本属性存储，按换行/分号切条；种子数据的 PREVENTS 关系作为兜底。"""
        cypher = "MATCH (d:Disease {name: $name}) RETURN d.prevent_text AS value, d.source AS source"
        rel_cypher = "MATCH (d:Disease {name: $name})-[:PREVENTS]->(p:Prevent) RETURN p.name AS value, p.source AS source ORDER BY p.name LIMIT 20"
        with self.driver.session() as session:
            canonical = entity
            rows = session.run(cypher, name=canonical).data()
            if not any(r.get("value") for r in rows):
                alias_row = session.run(
                    "MATCH (d:Disease)-[:ALIAS_OF]->(a:Disease {name: $name}) RETURN d.name AS canonical LIMIT 1",
                    name=entity,
                ).single()
                if alias_row:
                    canonical = alias_row["canonical"]
                    rows = session.run(cypher, name=canonical).data()
            rel_rows = session.run(rel_cypher, name=canonical).data()
        items = []
        for row in rows:
            for part in split_prevent(row.get("value")):
                items.append({"value": part, "source": row.get("source")})
        items.extend(rel_rows)
        return {
            "canonical": canonical,
            "rows": items,
            "cypher": cypher,
            "paths": [f"{canonical}.prevent_text → {r['value']}" for r in items if r.get("value")],
        }

    def _query_prop(self, entity: str, prop: str, cn: str) -> dict:
        """治疗方案 / 治疗周期直接读疾病节点属性（cure_way / cure_lasttime）。"""
        def norm(value) -> str:
            # 有些疾病该字段是列表（多条治疗方式），统一拼成文本
            if isinstance(value, (list, tuple)):
                return "、".join(str(x).strip() for x in value if str(x).strip())
            return str(value).strip() if value is not None else ""

        cypher = f"MATCH (d:Disease {{name: $name}}) RETURN d.{prop} AS value, d.source AS source"
        with self.driver.session() as session:
            canonical = entity
            rows = [r for r in session.run(cypher, name=canonical).data() if norm(r.get("value"))]
            if not rows:
                alias_row = session.run(
                    "MATCH (d:Disease)-[:ALIAS_OF]->(a:Disease {name: $name}) RETURN d.name AS canonical LIMIT 1",
                    name=entity,
                ).single()
                if alias_row:
                    canonical = alias_row["canonical"]
                    rows = [r for r in session.run(cypher, name=canonical).data() if norm(r.get("value"))]
        for row in rows:
            row["value"] = norm(row.get("value"))
        return {
            "canonical": canonical,
            "rows": rows,
            "cypher": cypher,
            "paths": [f"{canonical}.{prop} → {r['value']}" for r in rows],
        }

    def _query_possible_disease(self, entity: str) -> dict:
        """症状 → 可能疾病：反向遍历 Symptom<-HAS_SYMPTOM-Disease，先精确后模糊。"""
        exact = (
            "MATCH (s:Symptom {name: $name})<-[:HAS_SYMPTOM]-(d:Disease) "
            "RETURN DISTINCT d.name AS value, d.source AS source ORDER BY d.name LIMIT 12"
        )
        fuzzy = (
            "MATCH (s:Symptom)<-[:HAS_SYMPTOM]-(d:Disease) WHERE s.name CONTAINS $name "
            "RETURN DISTINCT d.name AS value, d.source AS source ORDER BY d.name LIMIT 12"
        )
        with self.driver.session() as session:
            rows = session.run(exact, name=entity).data()
            cypher = exact
            if not rows:
                rows = session.run(fuzzy, name=entity).data()
                cypher = fuzzy
        return {
            "canonical": entity,
            "rows": rows,
            "cypher": cypher,
            "paths": [f"{r['value']}-[:HAS_SYMPTOM]->{entity}" for r in rows if r.get("value")],
        }

    def query_symptom_drug(self, symptom: str) -> dict:
        """症状本身没有直接药物：走 症状→疾病→药物 两跳，按药物条目数排序取前 5 个疾病。"""
        cypher = (
            "MATCH (d:Disease)-[:HAS_SYMPTOM]->(:Symptom {name: $name}) "
            "MATCH (d)-[:HAS_DRUG]->(g:Drug) "
            "WITH d, count(g) AS n, collect(g.name)[0..3] AS drugs "
            "RETURN d.name AS disease, n, drugs ORDER BY n DESC LIMIT 5"
        )
        with self.driver.session() as session:
            rows = session.run(cypher, name=symptom).data()
        if not rows:
            return {"canonical": symptom, "rows": [], "cypher": cypher, "paths": [], "facts": []}
        lines = [f"「{symptom}」是症状，不能直接对应到某一种药。以下疾病可能以它为主要表现（按相关药物条目数排序）："]
        for row in rows:
            lines.append(f"· {row['disease']}：{'、'.join(row['drugs'])} 等")
        lines.append("同一症状可能对应多种疾病，用药方向差异很大；请先就诊明确诊断，不要自行按症状服药。")
        return {
            "canonical": symptom,
            "rows": [{"value": row["disease"], "source": "graph"} for row in rows],
            "cypher": cypher,
            "paths": [f"{row['disease']}-[:HAS_SYMPTOM]->{symptom}" for row in rows],
            "facts": [row["disease"] for row in rows],
            "answer": "\n".join(lines),
        }

    def query_drug(self, drug: str) -> dict:
        """药品视角：反向查该药在图中关联的疾病，回答「这药是治什么的」。"""
        exact = ("MATCH (d:Disease)-[:HAS_DRUG]->(g:Drug {name: $name}) "
                 "RETURN DISTINCT d.name AS value, d.source AS source ORDER BY d.name LIMIT 15")
        fuzzy = ("MATCH (d:Disease)-[:HAS_DRUG]->(g:Drug) WHERE g.name CONTAINS $name "
                 "RETURN DISTINCT d.name AS value, d.source AS source ORDER BY d.name LIMIT 15")
        name_cypher = ("MATCH (g:Drug) WHERE g.name CONTAINS $name "
                       "RETURN g.name AS name ORDER BY size(g.name) LIMIT 1")
        with self.driver.session() as session:
            rows = session.run(exact, name=drug).data()
            cypher, canonical = exact, drug
            if not rows:
                rows = session.run(fuzzy, name=drug).data()
                cypher = fuzzy
                hit = session.run(name_cypher, name=drug).single()
                if hit:
                    canonical = hit["name"]
        values = [r["value"] for r in rows if r.get("value")]
        answer = ""
        if values:
            answer = (f"「{canonical}」在知识图谱中与以下疾病存在用药关联：{'、'.join(values[:12])}。"
                      f"具体适应症、剂量与禁忌需由医生或药师确认，请勿自行按药名服药。{schema.SAFETY_TAIL}")
        return {
            "canonical": canonical,
            "rows": rows,
            "cypher": cypher,
            "paths": [f"{r['value']}-[:HAS_DRUG]->{canonical}" for r in rows if r.get("value")],
            "facts": values,
            "answer": answer,
        }

    def suggest(self, text: str) -> list[str]:
        """图谱里找名称相近的疾病/药品，用于未识别时给出可操作的替代问法。"""
        q = text.strip(" ?,.，。！!")
        if len(q) < 2:
            return []
        cypher = ("MATCH (n) WHERE (n:Disease OR n:Drug) "
                  "AND (n.name CONTAINS $q OR $q CONTAINS n.name) "
                  "RETURN labels(n)[0] AS label, n.name AS name ORDER BY size(n.name) LIMIT 5")
        try:
            with self.driver.session() as session:
                rows = session.run(cypher, q=q).data()
        except Exception as exc:
            logger.warning("suggest failed: %s", exc)
            return []
        return [f"{r['name']}（{schema.LABEL_CN.get(r['label'], r['label'])}）" for r in rows]

    def query_case(self, entity: str, entity_id: str = "") -> dict:
        """病例摘要：把疾病概述、症状、用药、检查、预防合并成一份结构化病例。"""
        cypher = (
            "MATCH (d:Disease {name: $name}) "
            "OPTIONAL MATCH (d)-[:HAS_DRUG]->(drug:Drug) "
            "OPTIONAL MATCH (d)-[:HAS_SYMPTOM]->(sym:Symptom) "
            "OPTIONAL MATCH (d)-[:NEED_CHECK]->(chk:Check) "
            "RETURN d.name AS canonical, d.desc AS desc, d.prevent_text AS prevent, d.source AS source, "
            "collect(DISTINCT drug.name) AS drugs, collect(DISTINCT sym.name) AS symptoms, "
            "collect(DISTINCT chk.name) AS checks"
        )
        # ICD-10 补充节点只有病名与编码，没有内容；按“最长前缀”回落到真正有内容的规范节点
        prefix_cypher = (
            "MATCH (d:Disease) WHERE $name STARTS WITH d.name AND d.name <> $name "
            "WITH d, COUNT { (d)--() } AS rels ORDER BY rels DESC LIMIT 5 "
            "OPTIONAL MATCH (d)-[:HAS_DRUG]->(drug:Drug) "
            "OPTIONAL MATCH (d)-[:HAS_SYMPTOM]->(sym:Symptom) "
            "OPTIONAL MATCH (d)-[:NEED_CHECK]->(chk:Check) "
            "RETURN d.name AS canonical, d.desc AS desc, d.prevent_text AS prevent, d.source AS source, "
            "collect(DISTINCT drug.name) AS drugs, collect(DISTINCT sym.name) AS symptoms, "
            "collect(DISTINCT chk.name) AS checks, rels "
            "ORDER BY (CASE WHEN coalesce(desc, '') <> '' THEN 1 ELSE 0 END) DESC, rels DESC LIMIT 1"
        )
        with self.driver.session() as session:
            rows = []
            for name in [entity, entity_id]:
                if not name:
                    continue
                rows = session.run(cypher, name=name).data()
                if rows and _case_has_content(rows[0]):
                    break
            if not rows or not _case_has_content(rows[0]):
                rows = session.run(prefix_cypher, name=entity).data()
            if not rows or not _case_has_content(rows[0]):
                alias_row = session.run(
                    "MATCH (d:Disease)-[:ALIAS_OF]->(a:Disease {name: $name}) RETURN d.name AS canonical LIMIT 1",
                    name=entity,
                ).single()
                if alias_row:
                    rows = session.run(cypher, name=alias_row["canonical"]).data()
            canonical = rows[0]["canonical"] if rows else entity
        row = rows[0] if rows else {}
        drugs = [x for x in row.get("drugs") or [] if x][:10]
        symptoms = [x for x in row.get("symptoms") or [] if x][:10]
        checks = [x for x in row.get("checks") or [] if x][:10]
        prevent = split_prevent(row.get("prevent"))[:4]
        desc = (row.get("desc") or "").strip()
        source = row.get("source") or ""

        facts, paths = [], []
        if desc:
            facts.append(f"疾病概述：{desc[:120]}")
            paths.append(f"{canonical}.desc → {desc[:40]}")
        if symptoms:
            facts.append(f"典型症状：{'、'.join(symptoms)}")
            paths.extend(f"{canonical}-[:HAS_SYMPTOM]->{x}" for x in symptoms)
        if drugs:
            facts.append(f"常用药物：{'、'.join(drugs)}")
            paths.extend(f"{canonical}-[:HAS_DRUG]->{x}" for x in drugs)
        if checks:
            facts.append(f"建议检查：{'、'.join(checks)}")
            paths.extend(f"{canonical}-[:NEED_CHECK]->{x}" for x in checks)
        if prevent:
            facts.append(f"预防要点：{'；'.join(prevent)}")
            paths.extend(f"{canonical}.prevent_text → {x}" for x in prevent)

        answer = ""
        if facts:
            answer = f"「{canonical}」病例摘要：\n" + "\n".join(f"- {f}" for f in facts) + f"\n\n{schema.SAFETY_TAIL}"
        evidence_rows = [{"value": f, "source": source} for f in facts]
        return {
            "canonical": canonical,
            "rows": evidence_rows,
            "facts": facts,
            "cypher": cypher,
            "paths": paths,
            "answer": answer,
        }

    # ---------- 5. 答案生成 ----------
    def answer(self, question: str, debug: bool = False, session_id: str = "") -> dict:
        t0 = time.time()
        text = self.preprocess(question)
        text, alias_hits = synonyms.normalize(text)
        t1 = time.time()
        entity = self.ner(text)
        t2 = time.time()
        intent = self.classify(text, entity["text"])
        # 追问继承：本轮没识别到实体、意图属于可答范围、且问句带追问线索时，沿用上一轮实体
        inherited = ""
        if session_id and not entity["text"] and intent["intent"] in schema.SUPPORTED_INTENTS:
            inherited = self._inherited_entity(text, session_id)
            if inherited:
                prev = self._session_last(session_id)
                entity = {"text": inherited, "type": prev.get("entity_type") or schema.LABEL_DISEASE,
                          "id": "", "confidence": 0.95, "source": "session"}
                intent = self.classify(text, entity["text"])
        t3 = time.time()

        facts, rows, cypher, canonical, paths = [], [], "", entity["text"], []
        # ---------- 病例摘要：一次返回概述/症状/用药/检查/预防 ----------
        case_answer = ""
        drug_answer = ""
        # 只问药名（芬必得、阿莫西林）时按药品视角回答：反向查该药关联的疾病；
        # 病例/治疗/周期/相互作用这类明确问法不抢答，仍走原有分支
        drug_focus = (bool(entity["text"]) and entity["type"] == schema.LABEL_DRUG
                      and intent["intent"] not in (schema.INTENT_ASK_CASE, schema.INTENT_ASK_PLAN,
                                                   schema.INTENT_ASK_CYCLE, schema.INTENT_ASK_INTERACTION,
                                                   schema.INTENT_ASK_COMPLICATION))
        # “XX是什么病”但实体本身就是疾病时（如“长期失眠多梦是什么病”），按病例摘要回答
        reverse_as_case = (intent["intent"] == schema.INTENT_ASK_POSSIBLE_DISEASE
                           and entity["type"] == schema.LABEL_DISEASE)
        if drug_focus:
            # 药品问句统一按「推荐药物」意图呈现，避免模型把药名判成症状类意图
            intent = {"intent": schema.INTENT_ASK_DRUG,
                      "confidence": max(intent["confidence"], 0.9),
                      "source": f"{intent['source']}+drug_focus"}
        if entity["text"] and (intent["intent"] == schema.INTENT_ASK_CASE or reverse_as_case):
            result = self.query_case(entity["text"], entity.get("id", ""))
        elif drug_focus:
            result = self.query_drug(entity["text"])
            drug_answer = result.get("answer", "")
        elif entity["text"] and intent["intent"] in schema.SUPPORTED_INTENTS:
            if intent["intent"] == schema.INTENT_ASK_DRUG and entity["type"] == schema.LABEL_SYMPTOM:
                # 症状本身没有药物关系，走 症状→疾病→药物 两跳，避免「拉肚子吃什么药」直接空答
                result = self.query_symptom_drug(entity["text"])
            elif intent["intent"] == schema.INTENT_ASK_DRUG and entity["type"] == schema.LABEL_DISEASE:
                result = self.query(entity["text"], intent["intent"])
                if not result["rows"]:
                    result = self.query_symptom_drug(entity["text"]) or result
            else:
                result = self.query(entity["text"], intent["intent"])
        else:
            result = None
            # 没走 Cypher 也要留痕：排查时先看这里就能区分“没查询”与“查询为空”
            query_log.info("skip entity=%r intent=%s reason=%s", entity["text"], intent["intent"],
                           "no_entity" if not entity["text"] else "intent_not_supported")
        if result:
            rows, cypher, canonical = result["rows"], result["cypher"], result["canonical"]
            paths = result.get("paths") or []
            facts = result.get("facts") or [r["value"] for r in rows if r.get("value")]
            case_answer = result.get("answer", "")
            # 「XX是什么病」而 X 本身就是疾病时，先点明这一点再给病例摘要，避免答案类型看起来像答非所问
            if reverse_as_case and case_answer:
                case_answer = f"「{canonical}」本身即是一种疾病，并非其他疾病的症状表现。\n{case_answer}"
        t4 = time.time()

        status, answer = self._render(text, entity, intent, facts, rows, cypher, canonical,
                                      case_answer, drug_answer)
        total = round((time.time() - t0) * 1000, 1)
        response = {
            "question": question,
            "answer": answer,
            "status": status,
            "entity": canonical,
            "entity_type": entity["type"],
            "intent": intent["intent"],
            "intent_cn": schema.INTENT_CN.get(intent["intent"], "未知意图"),
            "facts": facts,
            "confidence": {"ner": entity["confidence"], "intent": intent["confidence"]},
            "evidence": {
                "cypher": cypher,
                "paths": paths,
                "sources": sorted({r.get("source") for r in rows if r.get("source")}),
                "entity_source": entity["source"],
                "intent_source": intent["source"],
            },
            "timings": {
                "preprocess": round((t1 - t0) * 1000, 1),
                "ner": round((t2 - t1) * 1000, 1),
                "intent": round((t3 - t2) * 1000, 1),
                "query": round((t4 - t3) * 1000, 1),
                "model": round((t2 - t1 + t3 - t2), 1),
                "total": total,
            },
            "safety_tip": schema.SAFETY_TIP,
        }
        if debug:
            response["trace"] = {
                "question": text, "tokens": [t for t in text],
                "entity": entity, "intent": intent, "facts": facts,
            }
        if alias_hits:
            response["evidence"]["aliases"] = alias_hits
        if session_id:
            response["session_id"] = session_id
            response["turn"] = self._save_turn(session_id, response)
            if inherited:
                response["inherited_entity"] = inherited
        self._log(response)
        return response

    def _render(self, text, entity, intent, facts, rows, cypher, canonical, case_answer="",
                drug_answer=""):
        # 1) 高风险优先（安全优先于作答）：孕产妇/急症词无条件触发，普通症状词需搭配限定词
        probe = text
        if (entity["text"] and entity["type"] == schema.LABEL_DISEASE
                and entity.get("source") == "dict"):
            # 只剔除词典核对过的病名（如「Ⅰ型肾小管性酸中毒」「大咯血」）；
            # 模型幻觉出的长 span 不剔除，否则「怀孕了能不能吃布洛芬」会把“怀孕”一起吞掉
            probe = text.replace(entity["text"], "")
        if any(p in probe for p in schema.ALWAYS_RISK):
            return "safety", schema.FALLBACK_SAFETY
        if (any(p in probe for p in schema.CONDITIONAL_RISK)
                and any(q in probe for q in schema.RISK_QUALIFIERS)):
            return "safety", schema.FALLBACK_SAFETY
        # 2) 待扩展问句：明确告知，不静默缺失
        if intent["intent"] in schema.PENDING_INTENTS:
            return "unsupported", schema.FALLBACK_UNSUPPORTED.format(
                entity=canonical or entity["text"], intent_cn=schema.INTENT_CN[intent["intent"]],
                path=schema.PENDING_INTENT_PLAN[intent["intent"]],
            )
        # 3) 药品视角：只给药名时回答它关联的疾病，而不是报“未识别到疾病”
        if drug_answer:
            if any(k in text for k in ("怎么吃", "用法", "用量", "吃几次", "副作用", "不良反应", "禁忌")):
                return "clarify", (f"知识图谱只收录药品与疾病的用药关联，不包含「{canonical}」的剂量、"
                                   f"用法或不良反应数据。请查看药品说明书或咨询药师、医生，"
                                   f"不要自行调整用量。{schema.SAFETY_TAIL}")
            return "ok", drug_answer
        # 4) 未识别实体：先给图谱里名称相近的条目，再退回请求补充疾病名
        if not entity["text"]:
            names = self.suggest(text)
            if names:
                return "clarify", (f"知识图谱中没有与「{text}」完全匹配的条目，名称相近的有："
                                   f"{'、'.join(names)}。可以用其中完整名称重新提问，"
                                   f"例如「{names[0].split('（')[0]} 吃什么药」。")
            if intent["source"] == "rule" and intent["intent"] in schema.SUPPORTED_INTENTS:
                return "clarify", schema.FALLBACK_CLARIFY.format(entity="相关疾病")
            return "empty", schema.FALLBACK_EMPTY_NO_ENTITY
        # 5) 未知意图 / 低置信度
        if intent["intent"] == schema.INTENT_UNKNOWN:
            return "clarify", schema.FALLBACK_UNKNOWN
        if min(entity["confidence"], intent["confidence"]) < config.CONF_THRESHOLD:
            return "clarify", schema.FALLBACK_CLARIFY.format(entity=entity["text"])
        # 6) 空结果：不编造；用药缺失但图谱有治疗方式时给出治疗方向，而不是直接拒答
        if not facts:
            if intent["intent"] == schema.INTENT_ASK_DRUG:
                alt = self._query_prop(entity["text"], "cure_way", "治疗方案")
                ways = [r["value"] for r in alt["rows"] if r.get("value")]
                if ways:
                    return "ok", (f"知识图谱暂未收录「{canonical}」的具体用药，"
                                  f"该病临床治疗以{'、'.join(ways[:3])}为主。{schema.SAFETY_TAIL}")
            return "empty", schema.FALLBACK_EMPTY.format(entity=canonical)
        # 7) 病例摘要：多段文本一次性返回
        if case_answer:
            return "ok", case_answer
        # 8) 正常模板
        template = schema.ANSWER_TEMPLATES[intent["intent"]]
        values = "、".join(facts[:12])
        return "ok", template.format(entity=canonical, values=values, tail=schema.SAFETY_TAIL)

    def _log(self, response: dict):
        try:
            doc = dict(response)
            doc["time"] = datetime.now().isoformat(timespec="seconds")
            self.mongo[config.MONGO_DB]["qa_logs"].insert_one(doc)
        except Exception as exc:
            logger.warning("qa log failed: %s", exc)

    # ---------- 6. 上下文记忆 ----------
    def _session_last(self, session_id: str) -> dict:
        """取该会话最近一轮的记录，用于追问时继承实体。"""
        try:
            return self.mongo[config.MONGO_DB]["chat_sessions"].find_one(
                {"session_id": session_id}, sort=[("turn", -1)]) or {}
        except Exception as exc:
            logger.warning("session read failed: %s", exc)
            return {}

    def _inherited_entity(self, text: str, session_id: str) -> str:
        """只有「纯追问」问句才继承上一轮实体；带陌生实词的一律不猜。"""
        rest = text
        for word in FOLLOW_UP_FILLER:
            rest = rest.replace(word, "")
        for _, words in INTENT_KEYWORDS:
            for word in words:
                rest = rest.replace(word, "")
        if len(rest) > 4:
            return ""
        return self._session_last(session_id).get("entity", "")

    def _save_turn(self, session_id: str, response: dict) -> int:
        """记录当前轮次，并只保留最近 SESSION_KEEP 轮。"""
        coll = self.mongo[config.MONGO_DB]["chat_sessions"]
        try:
            turn = coll.count_documents({"session_id": session_id}) + 1
            coll.insert_one({
                "session_id": session_id, "turn": turn,
                "question": response.get("question", ""),
                "entity": response.get("entity", ""),
                "entity_type": response.get("entity_type", ""),
                "intent": response.get("intent", ""),
                "status": response.get("status", ""),
                "answer": (response.get("answer") or "")[:300],
                "time": datetime.now().isoformat(timespec="seconds"),
            })
            coll.delete_many({"session_id": session_id, "turn": {"$lte": turn - SESSION_KEEP}})
            return turn
        except Exception as exc:
            logger.warning("session write failed: %s", exc)
            return 0

    def health(self) -> dict:
        mongo_ok = neo4j_ok = False
        try:
            self.mongo.admin.command("ping")
            mongo_ok = True
        except Exception:
            pass
        try:
            with self.driver.session() as session:
                neo4j_ok = session.run("RETURN 1 AS ok").single()["ok"] == 1
        except Exception:
            pass
        return {
            "mongo": mongo_ok, "neo4j": neo4j_ok,
            "model": self.intent_model is not None,
            "dict_entities": len(self.entity_dict),
        }

    def regress(self, limit: int = 0) -> dict:
        """题库回归：题库数万条时默认按意图分层抽样，显式 limit 时按条数执行。"""
        from kb.question_bank import load_questions

        items = load_questions(limit)
        bank_total = len(items)
        if not limit and len(items) > REGRESS_SAMPLE:
            items = _stratified_sample(items, REGRESS_SAMPLE)
        passed, failures = 0, []
        for item in items:
            resp = self.answer(item["question"])
            expected = set(item.get("expected") or [])
            hit = expected.intersection(set(resp.get("facts") or []))
            if resp["status"] == "ok" and hit:
                passed += 1
            else:
                failures.append({"qid": item["qid"], "question": item["question"], "status": resp["status"], "facts": resp.get("facts", [])})
        total = len(items)
        return {
            "total": total,
            "bank_total": bank_total,
            "passed": passed,
            "pass_rate": round(passed / total, 4) if total else 0,
            "threshold": schema.QUESTION_PASS_RATE,
            "ok": total > 0 and passed / total >= schema.QUESTION_PASS_RATE,
            "failures": failures[:20],
        }


def _stratified_sample(items: list, size: int) -> list:
    """按 intent 分组等距抽样，保证四类问句都有覆盖。"""
    groups = {}
    for item in items:
        groups.setdefault(item.get("intent", ""), []).append(item)
    per = max(1, size // max(1, len(groups)))
    picked = []
    for rows in groups.values():
        step = max(1, len(rows) // per)
        picked.extend(rows[::step][:per])
    if len(picked) < size:
        chosen = {id(x) for x in picked}
        picked.extend(item for item in items if id(item) not in chosen)
    return picked[:size]
