"""冒烟：只入库 md 语料，再验证两个演示问句是否带出品牌厂家。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, "/app")

from rag import ingest, store  # noqa: E402
from rag.pipeline import rag_answer  # noqa: E402

store.init_collection(drop=True)
md_files = sorted(Path("data/corpus").glob("*.md"))
print("ingest", ingest.ingest_paths(md_files))
for q in ("发烧吃什么药？", "头痛吃什么药？"):
    r = rag_answer(q)
    print("====", q)
    print(json.dumps({"status": r["status"], "answer": r["answer"],
                      "timings": r["timings"],
                      "evidence": [e["section"] + "|" + str(e["score"]) for e in r["evidence"]]},
                     ensure_ascii=False, indent=1))
