"""本地 0.6B 向量模型编码：文档侧不加前缀，查询侧必须加 Instruct 前缀。

默认 local 后端：进程内 ONNX Runtime 加载 Qwen3-Embedding-0.6B(int8)，
不需要额外常驻模型服务；EMBED_BACKEND=ollama 时改走 Ollama 兼容接口。
"""
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from config import (EMBED_BACKEND, EMBED_BATCH, EMBED_DIM, EMBED_MAX_LEN,
                    EMBED_MODEL, EMBED_MODEL_DIR, EMBED_THREADS, EMBED_WORKERS,
                    OLLAMA_API_KEY, OLLAMA_BASE_URL)

TASK = "Given a medical question, retrieve the most relevant evidence passages."

_session = None
_tokenizer = None
_lock = threading.Lock()


def _load_local():
    """懒加载 ONNX 会话与分词器，进程内只加载一次。"""
    global _session, _tokenizer
    if _session is not None:
        return _session, _tokenizer
    with _lock:
        if _session is None:
            model_path = EMBED_MODEL_DIR / "onnx" / "model_int8.onnx"
            if not model_path.exists():
                raise FileNotFoundError(f"缺少本地向量模型 {model_path}")
            opts = ort.SessionOptions()
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            if EMBED_THREADS > 0:
                opts.intra_op_num_threads = EMBED_THREADS
            _session = ort.InferenceSession(str(model_path), sess_options=opts,
                                            providers=["CPUExecutionProvider"])
            tok = Tokenizer.from_file(str(EMBED_MODEL_DIR / "tokenizer.json"))
            tok.enable_truncation(max_length=EMBED_MAX_LEN)
            pad_id = tok.token_to_id("<|endoftext|>")
            tok.enable_padding(direction="left", pad_id=pad_id or 0,
                               pad_token="<|endoftext|>" if pad_id is not None else "[PAD]")
            _tokenizer = tok
    return _session, _tokenizer


def _encode_local(texts: list[str]) -> list[list[float]]:
    session, tokenizer = _load_local()
    encs = tokenizer.encode_batch(texts)
    ids = np.array([e.ids for e in encs], dtype=np.int64)
    mask = np.array([e.attention_mask for e in encs], dtype=np.int64)
    feeds = {
        "input_ids": ids,
        "attention_mask": mask,
        "position_ids": np.tile(np.arange(ids.shape[1], dtype=np.int64), (ids.shape[0], 1)),
    }
    # 该导出图把 KV cache 列为必填输入；单次前向只需传零长度的 past
    for inp in session.get_inputs():
        if inp.name.startswith("past_key_values."):
            shape = [ids.shape[0] if isinstance(d, str) and d == "batch_size"
                     else 0 if isinstance(d, str)
                     else d for d in inp.shape]
            feeds[inp.name] = np.zeros(shape, dtype=np.float32)
    names = {i.name for i in session.get_inputs()}
    feeds = {k: v for k, v in feeds.items() if k in names}
    out_names = [o.name for o in session.get_outputs()]
    outputs = session.run(["last_hidden_state"] if "last_hidden_state" in out_names else None, feeds)
    hidden = outputs[0]
    # 左填充时最后一个位置就是最后一个真实 token（last-token pooling）
    last = hidden[:, -1, :].astype(np.float32)
    norm = np.linalg.norm(last, axis=1, keepdims=True)
    norm[norm == 0] = 1.0
    return (last / norm).tolist()


def _encode_ollama(texts: list[str]) -> list[list[float]]:
    from openai import OpenAI

    client = OpenAI(base_url=OLLAMA_BASE_URL, api_key=OLLAMA_API_KEY, timeout=120, max_retries=2)
    resp = client.embeddings.create(model=EMBED_MODEL, input=texts)
    return [d.embedding for d in resp.data]


def _encode(texts: list[str]) -> list[list[float]]:
    vectors = _encode_local(texts) if EMBED_BACKEND == "local" else _encode_ollama(texts)
    for vec in vectors:
        if len(vec) != EMBED_DIM:
            raise ValueError(f"向量维度 {len(vec)} 与配置 {EMBED_DIM} 不一致")
    return vectors


def encode_query(question: str) -> list[float]:
    """问句编码：带 Instruct 前缀，与文档侧编码严格区分。"""
    text = f"Instruct: {TASK}\nQuery: {question}"
    return _encode([text])[0]


def encode_docs(texts: list[str]) -> list[list[float]]:
    """文档编码：不加前缀；多个批次按 EMBED_WORKERS 并行，输出顺序与输入一致。

    实测（64 条 200 字文本，纯 CPU）：串行 12.8 条/秒、2 线程 15.1 条/秒（1.18x）、
    4 线程 14.3 条/秒（1.11x），故默认 2，不建议再往上加——ORT 的 intra-op 线程会互相抢核。
    """
    batches = [texts[i:i + EMBED_BATCH] for i in range(0, len(texts), EMBED_BATCH)]
    if EMBED_WORKERS <= 1 or len(batches) <= 1:
        return [vec for batch in batches for vec in _encode(batch)]
    with ThreadPoolExecutor(max_workers=EMBED_WORKERS) as pool:
        results = list(pool.map(_encode, batches))
    return [vec for part in results for vec in part]


def encode_health() -> int:
    """编码冒烟：返回向量维度，失败返回 0。"""
    try:
        return len(encode_query("健康检查"))
    except Exception:
        return 0
