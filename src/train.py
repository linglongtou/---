"""模型训练：BiLSTM 命名实体识别 + TextCNN 意图分类，仅当 F1 创新高时保存模型。"""
import json
import random

import config
import schema

try:
    import torch
    import torch.nn as nn
    import torch.nn.functional as F
except ImportError:  # 未安装 torch 时仍允许其它模块导入本文件
    torch = None
    nn = None
    F = None


if torch is not None:
    class BiLSTM_NER(nn.Module):
        """Embedding -> BiLSTM -> Linear，逐字预测 BIO 标签。"""

        def __init__(self, vocab_size, emb_dim, hidden_dim, num_tags, pad_id=0):
            super().__init__()
            self.embedding = nn.Embedding(vocab_size, emb_dim, padding_idx=pad_id)
            self.lstm = nn.LSTM(emb_dim, hidden_dim, num_layers=1, batch_first=True, bidirectional=True)
            self.classifier = nn.Linear(hidden_dim * 2, num_tags)

        def forward(self, input_ids):
            emb = self.embedding(input_ids)
            output, _ = self.lstm(emb)
            return self.classifier(output)


    class TextCNN(nn.Module):
        """多尺度卷积 + MaxPool + Concat + Linear。"""

        def __init__(self, vocab_size, embed_dim, num_classes, kernel_sizes=(3, 4, 5)):
            super().__init__()
            self.embedding = nn.Embedding(vocab_size, embed_dim, padding_idx=0)
            self.convs = nn.ModuleList([nn.Conv1d(embed_dim, 128, k) for k in kernel_sizes])
            self.fc = nn.Linear(128 * len(kernel_sizes), num_classes)

        def forward(self, input_ids):
            x = self.embedding(input_ids).transpose(1, 2)
            conv_outs = [F.relu(conv(x)).max(dim=2)[0] for conv in self.convs]
            return self.fc(torch.cat(conv_outs, dim=1))


INTENT_TEMPLATES = {
    schema.INTENT_ASK_DRUG: ["{d}吃什么药", "{d}用什么药", "{d}能吃什么药", "{d}的常用药物有哪些", "{d}推荐用什么药"],
    schema.INTENT_ASK_SYMPTOM: ["{d}有哪些症状", "{d}的症状表现", "{d}有什么表现", "{d}会出现哪些不适"],
    schema.INTENT_ASK_CHECK: ["{d}需要做什么检查", "{d}要化验什么", "{d}查什么项目", "{d}的相关检查有哪些"],
    schema.INTENT_ASK_PREVENT: ["{d}怎么预防", "如何预防{d}", "{d}的预防措施", "{d}平时怎么防"],
}

CORPUS_INTENT_KEYWORDS = [
    (schema.INTENT_ASK_CHECK, ("检查", "化验", "查什么")),
    (schema.INTENT_ASK_PREVENT, ("预防", "避免", "防止")),
    (schema.INTENT_ASK_SYMPTOM, ("症状", "表现", "不适")),
    (schema.INTENT_ASK_DRUG, ("吃什么", "用什么", "药物", "用药")),
]

# 疾病规模扩大到 8807 后，模板问句按等距抽样控制训练时长与 NER 标签比例
TEMPLATE_DISEASE_LIMIT = 300
BANK_TRAIN_LIMIT = 800

_corpus_added = 0


def _previous_best(key: str) -> float:
    """读取上一次训练日志中的最佳 F1，作为本次是否保存模型的基线。"""
    path = config.MODEL_DIR / "train_log.json"
    if not path.exists():
        return -1.0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return float((data.get(key) or {}).get("best_f1", -1.0))
    except (ValueError, TypeError, OSError):
        return -1.0


def build_corpus_intent_samples(limit_per_intent: int = 300) -> list:
    """从已采集的 10,000 条真实问答中按问句关键词打意图标签，扩充意图训练集。"""
    try:
        import corpus

        questions = corpus.all_questions(limit=10000)
    except Exception:
        return []
    samples, seen, counts = [], set(), {}
    for question in questions:
        if question in seen or len(question) > 60:
            continue
        # 取最先出现的关键词所属意图，接近用户提问的“主诉求”
        hits = []
        for intent, keywords in CORPUS_INTENT_KEYWORDS:
            for kw in keywords:
                pos = question.find(kw)
                if pos >= 0:
                    hits.append((pos, intent))
        if not hits:
            continue
        intent = min(hits)[1]
        if counts.get(intent, 0) >= limit_per_intent:
            continue
        seen.add(question)
        samples.append({"question": question, "intent": intent, "source": "corpus"})
        counts[intent] = counts.get(intent, 0) + 1
    return samples


def load_disease_names() -> list:
    names = set()
    if config.DICT_PATH.exists():
        with config.DICT_PATH.open("r", encoding="utf-8") as f:
            for name, info in json.load(f).items():
                if info.get("type") == "Disease":
                    names.add(name)
    if not names:
        names = {"感冒", "风热感冒", "高血压", "糖尿病", "急性咽炎", "慢性胃炎"}
    names = sorted(names)
    if len(names) > TEMPLATE_DISEASE_LIMIT:
        step = len(names) / TEMPLATE_DISEASE_LIMIT
        names = [names[int(i * step)] for i in range(TEMPLATE_DISEASE_LIMIT)]
    return names


def build_entity_lexicon() -> dict:
    if not config.DICT_PATH.exists():
        return {}
    with config.DICT_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def build_intent_samples() -> list:
    samples = []
    for disease in load_disease_names():
        for intent, templates in INTENT_TEMPLATES.items():
            for template in templates:
                samples.append({"question": template.format(d=disease), "intent": intent})
    # 混入题库中的真实问句，保证与业务一致
    try:
        from kb.question_bank import load_questions

        for item in load_questions(limit=BANK_TRAIN_LIMIT):
            if item.get("intent") in INTENT_TEMPLATES:
                samples.append({"question": item["question"], "intent": item["intent"]})
    except Exception:
        pass
    # 混入已采集的 10,000 条真实问答（按问句关键词打标签）
    corpus_samples = build_corpus_intent_samples(config.CORPUS_TRAIN_MAX // 4)
    samples.extend(corpus_samples)
    global _corpus_added
    _corpus_added = len(corpus_samples)
    # 去重
    seen, unique = set(), []
    for s in samples:
        if s["question"] not in seen:
            seen.add(s["question"])
            unique.append(s)
    return unique


def char_vocab(samples: list, lexicon: dict) -> dict:
    chars = set("".join(s["question"] for s in samples))
    chars.update("".join(lexicon.keys()))
    vocab = {"<PAD>": 0, "<UNK>": 1}
    for ch in sorted(chars):
        if ch not in vocab:
            vocab[ch] = len(vocab)
    return vocab


def to_bio(question: str, lexicon: dict) -> list:
    tags = ["O"] * len(question)
    for entity, info in sorted(lexicon.items(), key=lambda x: len(x[0]), reverse=True):
        label = info.get("type", "UNKNOWN")
        start = question.find(entity)
        while start != -1:
            if all(t == "O" for t in tags[start:start + len(entity)]):
                tags[start] = f"B-{label}"
                for i in range(start + 1, start + len(entity)):
                    tags[i] = f"I-{label}"
            start = question.find(entity, start + len(entity))
    return tags


def build_ner_samples(lexicon: dict) -> list:
    # 语料问句大多不含图谱实体，混入会把 NER 训成“全 O”，故只保留模板与题库问句
    sentences = [s for s in build_intent_samples() if s.get("source") != "corpus"]
    rows = []
    for item in sentences:
        q = item["question"]
        rows.append({"question": q, "tags": to_bio(q, lexicon)})
    return rows


def _split(rows: list, seed: int = 42) -> tuple:
    random.Random(seed).shuffle(rows)
    n = len(rows)
    a, b = int(n * 0.8), int(n * 0.9)
    return rows[:a], rows[a:b], rows[b:]


def _metrics(pred, gold, positive_ids=None) -> dict:
    correct = sum(p == g for p, g in zip(pred, gold))
    total = len(gold) or 1
    tp = sum(1 for p, g in zip(pred, gold) if p == g and g != 0)
    fp = sum(1 for p, g in zip(pred, gold) if p != g and p != 0)
    fn = sum(1 for p, g in zip(pred, gold) if p != g and g != 0)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"acc": round(correct / total, 4), "precision": round(precision, 4), "recall": round(recall, 4), "f1": round(f1, 4)}


def train_ner(vocab: dict, tag_list: list, rows: list, log: dict, baseline: float = -1.0) -> dict:
    X = [[vocab.get(ch, 1) for ch in row["question"]][: config.MAX_SEQ_LEN] for row in rows]
    Y = [[tag_list.index(t) for t in row["tags"]][: config.MAX_SEQ_LEN] for row in rows]
    pad = lambda seq, value: seq + [value] * (config.MAX_SEQ_LEN - len(seq))
    X = [pad(x, 0) for x in X]
    Y = [pad(y, 0) for y in Y]
    train_rows, dev_rows, test_rows = _split(list(zip(X, Y)))
    model = BiLSTM_NER(len(vocab), 64, 128, len(tag_list))
    optimizer = torch.optim.Adam(model.parameters(), lr=config.TRAIN_LR)
    criterion = nn.CrossEntropyLoss(ignore_index=0)
    best_f1, saved_f1, history, path = -1.0, -1.0, [], config.MODEL_DIR / "ner_best.pt"
    for epoch in range(1, config.TRAIN_EPOCHS + 1):
        model.train()
        total_loss = 0.0
        for i in range(0, len(train_rows), config.TRAIN_BATCH_SIZE):
            batch = train_rows[i:i + config.TRAIN_BATCH_SIZE]
            xb = torch.tensor([r[0] for r in batch], dtype=torch.long)
            yb = torch.tensor([r[1] for r in batch], dtype=torch.long)
            optimizer.zero_grad()
            loss = criterion(model(xb).view(-1, len(tag_list)), yb.view(-1))
            loss.backward()
            optimizer.step()
            total_loss += loss.item()
        metrics = _eval_ner(model, dev_rows, tag_list) if dev_rows else {"f1": 0, "acc": 0, "precision": 0, "recall": 0}
        history.append({"epoch": epoch, "loss": round(total_loss / max(1, len(train_rows) / config.TRAIN_BATCH_SIZE), 4), **metrics})
        best_f1 = max(best_f1, metrics["f1"])
        if metrics["f1"] > saved_f1 and metrics["f1"] > baseline:
            saved_f1 = metrics["f1"]
            torch.save(model.state_dict(), path)
    log["ner"] = {"best_f1": best_f1, "prev_best": baseline, "saved": saved_f1 >= 0, "history": history, "model": str(path.name)}
    return {"history": history, "best_f1": best_f1, "saved": saved_f1 >= 0}


def _eval_ner(model, rows, tag_list) -> dict:
    model.eval()
    preds, gold = [], []
    with torch.no_grad():
        for x, y in rows:
            pred = model(torch.tensor([x], dtype=torch.long)).argmax(-1)[0].tolist()
            preds.extend(pred)
            gold.extend(y)
    return _metrics(preds, gold)


def train_intent(vocab: dict, intent_list: list, rows: list, log: dict, baseline: float = -1.0) -> dict:
    X = [[vocab.get(ch, 1) for ch in row["question"]][: config.MAX_SEQ_LEN] for row in rows]
    Y = [intent_list.index(row["intent"]) for row in rows]
    X = [x + [0] * (config.MAX_SEQ_LEN - len(x)) for x in X]
    train_rows, dev_rows, test_rows = _split(list(zip(X, Y)))
    model = TextCNN(len(vocab), 64, len(intent_list))
    optimizer = torch.optim.Adam(model.parameters(), lr=config.TRAIN_LR)
    criterion = nn.CrossEntropyLoss()
    best_f1, saved_f1, history, path = -1.0, -1.0, [], config.MODEL_DIR / "intent_best.pt"
    for epoch in range(1, config.TRAIN_EPOCHS + 1):
        model.train()
        total_loss = 0.0
        for i in range(0, len(train_rows), config.TRAIN_BATCH_SIZE):
            batch = train_rows[i:i + config.TRAIN_BATCH_SIZE]
            xb = torch.tensor([r[0] for r in batch], dtype=torch.long)
            yb = torch.tensor([r[1] for r in batch], dtype=torch.long)
            optimizer.zero_grad()
            loss = criterion(model(xb), yb)
            loss.backward()
            optimizer.step()
            total_loss += loss.item()
        metrics = _eval_intent(model, dev_rows)
        history.append({"epoch": epoch, "loss": round(total_loss / max(1, len(train_rows) / config.TRAIN_BATCH_SIZE), 4), **metrics})
        best_f1 = max(best_f1, metrics["f1"])
        if metrics["f1"] > saved_f1 and metrics["f1"] > baseline:
            saved_f1 = metrics["f1"]
            torch.save(model.state_dict(), path)
            # 兼容文档约定的默认模型路径，同样只在 F1 创新高时覆盖
            torch.save(model.state_dict(), config.MODEL_PATH)
    log["intent"] = {"best_f1": best_f1, "prev_best": baseline, "saved": saved_f1 >= 0, "history": history, "model": str(path.name)}
    return {"history": history, "best_f1": best_f1, "saved": saved_f1 >= 0}


def _eval_intent(model, rows) -> dict:
    model.eval()
    preds, gold = [], []
    with torch.no_grad():
        for x, y in rows:
            preds.append(int(model(torch.tensor([x], dtype=torch.long)).argmax(-1)[0]))
            gold.append(y)
    correct = sum(p == g for p, g in zip(preds, gold))
    labels = sorted(set(gold))
    f1s = []
    for label in labels:
        tp = sum(1 for p, g in zip(preds, gold) if p == g == label)
        fp = sum(1 for p, g in zip(preds, gold) if p == label and g != label)
        fn = sum(1 for p, g in zip(preds, gold) if p != label and g == label)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1s.append(2 * precision * recall / (precision + recall) if precision + recall else 0.0)
    return {
        "acc": round(correct / (len(gold) or 1), 4),
        "precision": round(sum(f1s) / (len(f1s) or 1), 4),
        "recall": round(sum(f1s) / (len(f1s) or 1), 4),
        "f1": round(sum(f1s) / (len(f1s) or 1), 4),
    }


def main(force: bool = False) -> dict:
    if torch is None:
        print("torch 未安装，跳过训练，问答将使用词典 + 规则兜底")
        return {"skipped": True, "reason": "torch missing"}
    config.MODEL_DIR.mkdir(parents=True, exist_ok=True)
    lexicon = build_entity_lexicon()
    intent_rows = build_intent_samples()
    ner_rows = build_ner_samples(lexicon)
    intent_list = schema.SUPPORTED_INTENTS
    tag_list = ["O"] + [f"{p}-{label}" for label in schema.LABELS for p in ("B", "I")]
    vocab = char_vocab(intent_rows, lexicon)

    with (config.MODEL_DIR / "vocab.json").open("w", encoding="utf-8") as f:
        json.dump(vocab, f, ensure_ascii=False)
    with (config.MODEL_DIR / "intent_labels.json").open("w", encoding="utf-8") as f:
        json.dump(intent_list, f, ensure_ascii=False)
    with (config.MODEL_DIR / "ner_tags.json").open("w", encoding="utf-8") as f:
        json.dump(tag_list, f, ensure_ascii=False)

    log = {"samples": {"intent": len(intent_rows), "ner": len(ner_rows), "corpus": _corpus_added}, "hyper": {
        "batch": config.TRAIN_BATCH_SIZE, "lr": config.TRAIN_LR, "epochs": config.TRAIN_EPOCHS}}
    # force：词典规模变化后旧模型的 F1 不可比，本次结果直接生效
    log["ner_result"] = train_ner(vocab, tag_list, ner_rows, log, -1.0 if force else _previous_best("ner"))
    log["intent_result"] = train_intent(vocab, intent_list, intent_rows, log, -1.0 if force else _previous_best("intent"))
    with (config.MODEL_DIR / "train_log.json").open("w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)
    print(json.dumps({"ner_f1": log["ner_result"]["best_f1"], "intent_f1": log["intent_result"]["best_f1"]}, ensure_ascii=False))
    return log


if __name__ == "__main__":
    main()
