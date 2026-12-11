"""语料解析 → 切块 → 实体标注 → 本地 0.6B 批量向量化 → Qdrant upsert。"""
import hashlib
import json
import re
import time
from pathlib import Path

from bs4 import BeautifulSoup

from config import BASE_DIR, CORPUS_DIR, DICT_PATH
from rag import drugs, embed, store

SUPPORTED = {".md", ".txt", ".html", ".htm", ".pdf", ".csv", ".jsonl"}
UPSERT_CHUNK = 256  # 每批编码 256 条并立即写库，兼顾进度可见与中断续跑
# 结构化问答数据集的字段别名
QUESTION_KEYS = ("question", "问题", "title")
ANSWER_KEYS = ("answer", "回答", "response", "content")
# 这些段落不切断，保证剂量与禁忌原文完整
PROTECT_KEYS = ("剂量", "用法用量", "禁忌", "孕妇", "哺乳", "儿童", "不良反应")


def load_entities() -> list[str]:
    """读取实体词典，最长优先，保证「风热感冒」先于「感冒」。"""
    try:
        data = json.loads(Path(DICT_PATH).read_text(encoding="utf-8"))
    except Exception:
        return []
    items: list[str] = []
    if isinstance(data, dict):
        for value in data.values():
            if isinstance(value, list):
                items.extend(v for v in value if isinstance(v, str))
    elif isinstance(data, list):
        items = [v for v in data if isinstance(v, str)]
    return sorted({e.strip() for e in items if e and e.strip()}, key=len, reverse=True)


ENTITIES = load_entities()


def _first(record: dict, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = record.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _record_block(record: dict) -> str:
    """把一条结构化问答转成「来源标签 + 问 + 答」的段落，首行即 chunk 的小节名。"""
    question = _first(record, QUESTION_KEYS)
    answer = _first(record, ANSWER_KEYS)
    if not question or not answer:
        return ""
    tag = "｜".join(x for x in (str(record.get("department") or "").strip(),
                                str(record.get("related_diseases") or "").strip()) if x)
    head = f"【{tag}】" if tag else "【问答】"
    return f"{head}{question}\n答：{answer}"


def read_csv(path: Path) -> str:
    import csv

    with open(path, encoding="utf-8-sig", newline="") as f:
        blocks = [_record_block(row) for row in csv.DictReader(f)]
    return "\n\n".join(b for b in blocks if b)


def read_jsonl(path: Path) -> str:
    blocks: list[str] = []
    with open(path, encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                blocks.append(_record_block(json.loads(line)))
            except json.JSONDecodeError:
                continue
    return "\n\n".join(b for b in blocks if b)


def read_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader
        return "\n\n".join((page.extract_text() or "") for page in PdfReader(str(path)).pages)
    if suffix == ".csv":
        return read_csv(path)
    if suffix == ".jsonl":
        return read_jsonl(path)
    raw = path.read_text(encoding="utf-8", errors="ignore")
    if suffix in {".html", ".htm"}:
        return BeautifulSoup(raw, "html.parser").get_text("\n")
    return raw


def split_blocks(text: str, size: int = 512, overlap: int = 64) -> list[str]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    blocks: list[str] = []
    buf = ""
    for para in paragraphs:
        if any(k in para for k in PROTECT_KEYS) and len(para) <= size * 2:
            if buf:
                blocks.append(buf.strip())
                buf = ""
            blocks.append(para)
            continue
        if buf and len(buf) + len(para) > size:
            blocks.append(buf.strip())
            buf = (buf[-overlap:] + "\n" + para).strip() if overlap else para
        else:
            buf = (buf + "\n" + para).strip() if buf else para
    if buf.strip():
        blocks.append(buf.strip())
    # 超长段落再按窗口硬切
    out: list[str] = []
    for block in blocks:
        if len(block) <= size * 2:
            out.append(block)
            continue
        for i in range(0, len(block), size):
            out.append(block[i:i + size + overlap])
    return [b for b in out if b.strip()]


def split_markdown(text: str) -> list[str]:
    """Markdown 按 ## 小节硬分块：一个知识点一个 chunk，避免短小节被合并、标题与实体错位。"""
    text = re.sub(r"\A\s*#\s+[^\n]*\n", "", text)  # 去掉文首一级标题
    blocks: list[str] = []
    for part in re.split(r"\n(?=##\s)", text):
        part = part.strip()
        if part:
            blocks.extend(split_blocks(part))
    return blocks


def split_and_tag(path: Path) -> list[dict]:
    text = read_text(path)
    if not text.strip():
        return []
    doc_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    chunks: list[dict] = []
    if path.suffix.lower() in {".csv", ".jsonl"}:
        # 结构化问答：一条记录一个 chunk，绝不跨题合并，保证引用不串题
        blocks = [b.strip() for b in text.split("\n\n") if b.strip()]
    elif path.suffix.lower() == ".md":
        blocks = split_markdown(text)
    else:
        blocks = split_blocks(text)
    for i, block in enumerate(blocks):
        first = block.splitlines()[0].lstrip("# ").strip()[:40] if block.splitlines() else ""
        chunks.append({
            "chunk_id": int(hashlib.sha256(f"{doc_hash}:{i}:{block}".encode("utf-8")).hexdigest()[:16], 16),
            "doc_id": doc_hash,
            "source": path.name,
            "section": first,
            "published": "",
            "evidence_level": "指南",
            "text": block,
            "entities": [e for e in ENTITIES if e in block],
        })
    return chunks


def ingest_paths(paths: list[Path]) -> dict:
    """增量入库：只对新增块编码，已存在的 chunk_id 跳过。"""
    stats = {"scanned": 0, "chunks": 0, "added": 0, "skipped": 0, "embed_ms": 0.0, "total_chunks": store.count_points()}
    fresh: list[dict] = []
    known = store.existing_ids()
    for path in paths:
        path = Path(path)
        if path.suffix.lower() not in SUPPORTED or not path.is_file():
            continue
        stats["scanned"] += 1
        chunks = split_and_tag(path)
        stats["chunks"] += len(chunks)
        for c in chunks:
            if c["chunk_id"] in known:
                stats["skipped"] += 1
            else:
                fresh.append(c)
    _flush(fresh, stats)
    stats["total_chunks"] = store.count_points()
    return stats


def _flush(fresh: list[dict], stats: dict) -> None:
    """分批编码 + 分批写库：既能打印真实进度，也让中途中断只丢最后一批。"""
    if not fresh:
        return
    t0 = time.perf_counter()
    total, done = len(fresh), 0
    for start in range(0, total, UPSERT_CHUNK):
        batch = fresh[start:start + UPSERT_CHUNK]
        vectors = embed.encode_docs([c["text"] for c in batch])
        for c, v in zip(batch, vectors):
            c["dense"] = v
        store.upsert_chunks(batch)
        done += len(batch)
        elapsed = time.perf_counter() - t0
        rate = done / elapsed if elapsed else 0.0
        eta = (total - done) / rate if rate else 0.0
        print(f"[ingest] {done}/{total} chunks  {rate:.2f}/s  "
              f"elapsed={elapsed:.0f}s  eta={eta:.0f}s", flush=True)
    stats["embed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    stats["added"] = total


def iter_corpus_files(corpus: Path = CORPUS_DIR) -> list[Path]:
    corpus = Path(corpus)
    if not corpus.exists():
        return []
    return sorted(p for p in corpus.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED)


def ingest_corpus(corpus: Path = CORPUS_DIR) -> dict:
    stats = ingest_paths(iter_corpus_files(corpus))
    labels = ingest_labels()
    for key in ("scanned", "chunks", "added", "skipped", "embed_ms"):
        stats[key] = round(stats.get(key, 0) + labels.get(key, 0), 2)
    stats["total_chunks"] = store.count_points()
    return stats


LABEL_PATH = BASE_DIR / "data" / "drugs" / "drug_labels.jsonl"
LABEL_SOURCE = "药品说明书（中国医药信息查询平台）"


def iter_label_chunks(limit: int = 0) -> list[dict]:
    """说明书一行一条记录 → 一个 chunk（药名做稳定 chunk_id，重复抓取不会翻倍）。"""
    if not Path(LABEL_PATH).exists():
        return []
    chunks: list[dict] = []
    seen: set[str] = set()
    with open(LABEL_PATH, encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            name = (row.get("name") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            texts = [t for t in drugs.label_texts(row) if len(t) >= drugs.LABEL_MIN_CHARS]
            for idx, text in enumerate(texts):
                chunks.append({
                    "chunk_id": int(hashlib.sha256(
                        f"drug::{name}::{idx}".encode("utf-8")).hexdigest()[:16], 16),
                    "doc_id": f"drug::{name}",
                    "source": LABEL_SOURCE,
                    "section": (row.get("dosage_form") or row.get("category") or "说明书")[:40],
                    "published": "",
                    "evidence_level": "说明书",
                    "text": text,
                    "entities": [e for e in ENTITIES if e in text],
                })
            if limit and len(chunks) >= limit:
                break
    return chunks


def ingest_labels(limit: int = 0) -> dict:
    """说明书增量入库：已存在的 chunk_id 跳过，可反复调用。"""
    stats = {"scanned": 1, "chunks": 0, "added": 0, "skipped": 0, "embed_ms": 0.0}
    chunks = iter_label_chunks(limit)
    known = store.existing_ids()
    fresh = []
    for c in chunks:
        if c["chunk_id"] in known:
            stats["skipped"] += 1
        else:
            fresh.append(c)
    stats["chunks"] = len(chunks)
    _flush(fresh, stats)
    stats["total_chunks"] = store.count_points()
    return stats


def reindex() -> dict:
    """换 embedding 模型后全量重建：drop collection → 重新入库。"""
    store.init_collection(drop=True)
    stats = ingest_corpus()
    stats["reindexed"] = True
    return stats


if __name__ == "__main__":
    print(ingest_corpus())
