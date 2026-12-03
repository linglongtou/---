"""图谱重建入口：读取结构化疾病数据，UNWIND 批量 MERGE 进 Neo4j，重复执行不翻倍。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rag import graph  # noqa: E402


def main() -> int:
    stats = graph.build()
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
