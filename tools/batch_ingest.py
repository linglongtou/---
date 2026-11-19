"""批量/全量入库：清空集合后重建，统计写入 logs/ingest-result.json。

用法（容器内）：
    python -u tools/batch_ingest.py
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rag import ingest, store  # noqa: E402

if __name__ == "__main__":
    store.init_collection(drop=True)
    t0 = time.perf_counter()
    stats = ingest.ingest_corpus()
    result = {
        "stats": stats,
        "wall_sec": round(time.perf_counter() - t0, 1),
        "points": store.count_points(),
        "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text, flush=True)
    (ROOT / "logs" / "ingest-result.json").write_text(text, encoding="utf-8")
