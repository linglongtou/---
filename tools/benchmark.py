"""B5-1 性能证据：对固定 100 题逐题计时，产出可复算的 JSON / CSV / 报告。

与评测脚本的区别：评测看「答得对不对」，这里只测「回答一次要多久」，并把
逐题的 embed / search / llm / verify / cypher / total 全部落盘，评审可以自己复跑核对。

用法：
    python tools/benchmark.py                      # 默认 http://localhost:8001
    python tools/benchmark.py --url http://localhost:8000 --tag A
"""
import argparse
import csv
import json
import platform
import statistics
import sys
import time
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

DEFAULT_QUESTIONS = BASE.parent / "评测结果_100问_20261126" / "questions_100.json"
WARMUP = 5


def pct(values: list[float], p: float) -> float:
    """线性插值分位数，样本少时也不失真。"""
    if not values:
        return 0.0
    data = sorted(values)
    k = (len(data) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(data) - 1)
    return round(data[lo] + (data[hi] - data[lo]) * (k - lo), 2)


def ask(url: str, question: str) -> dict:
    t0 = time.perf_counter()
    resp = requests.post(f"{url}/ask", json={"question": question}, timeout=120)
    wall = round((time.perf_counter() - t0) * 1000, 2)
    body = resp.json()
    timings = body.get("timings") or {}
    return {
        "status": body.get("status"),
        "path": body.get("path") or body.get("answer_source") or "",
        "total_ms": timings.get("total", wall),
        "wall_ms": wall,
        "embed_ms": timings.get("embed", 0.0),
        "search_ms": timings.get("search", 0.0),
        "llm_ms": timings.get("llm", 0.0),
        "verify_ms": timings.get("verify", 0.0),
        "cypher_ms": timings.get("cypher", 0.0),
        "answer_chars": len(body.get("answer") or ""),
        "evidence": len(body.get("evidence") or []),
        "table_rows": len((body.get("evidence_table") or {}).get("rows") or []),
        "model": body.get("model", ""),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8001")
    ap.add_argument("--questions", default=str(DEFAULT_QUESTIONS))
    ap.add_argument("--out", default=str(BASE / "evidence" / "benchmark"))
    ap.add_argument("--tag", default="B")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    questions = json.loads(Path(args.questions).read_text(encoding="utf-8"))

    health = requests.get(f"{args.url}/health", timeout=30).json()
    print(f"服务 {args.url}：向量 {health['qdrant']['points']} 点，图谱 {health['graph']['nodes']} 节点，"
          f"生成模式 {health['llm_api']['mode']}")

    for q in questions[:WARMUP]:
        ask(args.url, q["question"])
    print(f"预热 {WARMUP} 题完成，开始正式计时 {len(questions)} 题（串行）")

    rows, errors = [], []
    started = time.perf_counter()
    for i, q in enumerate(questions, 1):
        try:
            r = ask(args.url, q["question"])
        except Exception as exc:  # 单题失败不影响整轮，但要记录下来
            errors.append({"id": q["id"], "question": q["question"], "error": str(exc)[:120]})
            continue
        rows.append({"id": q["id"], "category": q["category"], "expected": q["expected"],
                     "question": q["question"], **r})
        if i % 25 == 0:
            print(f"  {i}/{len(questions)}")
    elapsed = round(time.perf_counter() - started, 2)

    totals = [r["total_ms"] for r in rows]
    walls = [r["wall_ms"] for r in rows]
    by_cat: dict[str, list[float]] = {}
    for r in rows:
        by_cat.setdefault(r["category"], []).append(r["total_ms"])

    def seg(key: str) -> float:
        vals = [r[key] for r in rows if r[key]]
        return round(statistics.mean(vals), 2) if vals else 0.0

    summary = {
        "tag": args.tag,
        "url": args.url,
        "samples": len(rows),
        "errors": len(errors),
        "elapsed_s": elapsed,
        "concurrency": 1,
        "metric": "服务端 timings.total（毫秒），另记客户端 wall_ms 含 HTTP 开销",
        "server": {
            "points": health["qdrant"]["points"],
            "graph_nodes": health["graph"]["nodes"],
            "llm_mode": health["llm_api"]["mode"],
            "embedding_dim": health["embedding"]["dim"],
        },
        "env": {
            "platform": platform.platform(),
            "processor": platform.processor(),
            "python": platform.python_version(),
            "cpu_count": __import__("os").cpu_count(),
        },
        "total_ms": {
            "mean": round(statistics.mean(totals), 2),
            "p50": pct(totals, 50), "p95": pct(totals, 95), "p99": pct(totals, 99),
            "max": round(max(totals), 2), "min": round(min(totals), 2),
        },
        "wall_ms": {"mean": round(statistics.mean(walls), 2), "p95": pct(walls, 95)},
        "stages_ms": {k: seg(k) for k in ("embed_ms", "search_ms", "llm_ms", "verify_ms", "cypher_ms")},
        "by_category": {k: {"n": len(v), "mean": round(statistics.mean(v), 2), "p95": pct(v, 95)}
                        for k, v in sorted(by_cat.items())},
        "status": {s: sum(1 for r in rows if r["status"] == s)
                   for s in sorted({r["status"] for r in rows})},
    }

    (out / f"benchmark_100_{args.tag}.json").write_text(
        json.dumps({"summary": summary, "rows": rows, "errors": errors}, ensure_ascii=False, indent=2),
        encoding="utf-8")

    with (out / f"benchmark_100_{args.tag}.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["id", "category", "expected", "question", "status", "path", "total_ms", "wall_ms",
                    "embed_ms", "search_ms", "llm_ms", "verify_ms", "cypher_ms", "answer_chars",
                    "evidence", "table_rows", "model"])
        for r in rows:
            w.writerow([r["id"], r["category"], r["expected"], r["question"], r["status"], r["path"],
                        r["total_ms"], r["wall_ms"], r["embed_ms"], r["search_ms"], r["llm_ms"],
                        r["verify_ms"], r["cypher_ms"], r["answer_chars"], r["evidence"],
                        r["table_rows"], r["model"]])

    t = summary["total_ms"]
    md = [
        f"# 方案{args.tag} 问答性能 benchmark（{len(rows)} 题，串行）",
        "",
        "## 口径",
        "",
        f"- 题目：`questions_100.json` 原样 100 题（同一次评测用的题集，文件随本目录附上）",
        f"- 并发：1（串行），避免并发干扰单次耗时",
        f"- 指标：服务端 `timings.total`；另记客户端 `wall_ms`（含 HTTP 往返）",
        f"- 预热：{WARMUP} 题不计入统计，避免模型首次加载与冷缓存干扰",
        f"- 复跑：`python tools/benchmark.py --url {args.url} --tag {args.tag}`",
        "",
        "## 环境",
        "",
        f"- {summary['env']['platform']}，{summary['env']['cpu_count']} 核，Python {summary['env']['python']}",
        f"- 向量库 {summary['server']['points']} 点，图谱 {summary['server']['graph_nodes']} 节点，"
        f"向量维度 {summary['server']['embedding_dim']}，生成模式 `{summary['server']['llm_mode']}`",
        "",
        "## 汇总",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 样本 | {len(rows)} 题（失败 {len(errors)}） |",
        f"| 平均 | {t['mean']} ms |",
        f"| P50 | {t['p50']} ms |",
        f"| P95 | {t['p95']} ms |",
        f"| P99 | {t['p99']} ms |",
        f"| 最小 / 最大 | {t['min']} / {t['max']} ms |",
        f"| 客户端 wall 平均 / P95 | {summary['wall_ms']['mean']} / {summary['wall_ms']['p95']} ms |",
        f"| 整轮耗时 | {summary['elapsed_s']} s |",
        "",
        "## 分段耗时（均值）",
        "",
        "| 阶段 | ms |",
        "|---|---|",
    ]
    for k, v in summary["stages_ms"].items():
        md.append(f"| {k.replace('_ms', '')} | {v} |")
    md += ["", "## 分类均值", "", "| 类别 | 题数 | 均值 ms | P95 ms |", "|---|---|---|---|"]
    for k, v in summary["by_category"].items():
        md.append(f"| {k} | {v['n']} | {v['mean']} | {v['p95']} |")
    md += ["", "## 状态分布", ""] + [f"- `{k}`：{v} 题" for k, v in summary["status"].items()]

    # 多轮对照：同目录已有的其它 run 一并列出，避免只报一次好看的数
    runs = []
    for p in sorted(out.glob("benchmark_100_*.json")):
        try:
            s = json.loads(p.read_text(encoding="utf-8"))["summary"]
            runs.append((s["tag"], s["samples"], s["total_ms"]))
        except (json.JSONDecodeError, KeyError):
            continue
    if len(runs) > 1:
        md += ["", "## 多轮对照", "",
               "| 运行 | 样本 | 均值 ms | P50 | P95 | P99 | 最大 |", "|---|---|---|---|---|---|---|"]
        for tag, n, v in runs:
            md.append(f"| {tag} | {n} | {v['mean']} | {v['p50']} | {v['p95']} | {v['p99']} | {v['max']} |")
        md += ["",
               "同一台机器上首轮通常偏慢（缓存未热、模型刚加载），续跑趋于稳定；"
               "两轮都保留在目录里，不做择优剔除。"]

    md += ["", "## 结论", "",
           f"本轮 {args.tag} 串行 100 题平均 {t['mean']} ms、P95 {t['p95']} ms；"
           "逐题明细见同目录 CSV 与 JSON，可换机器用同一条命令复跑对照。", ""]
    (out / f"benchmark_报告_{args.tag}.md").write_text("\n".join(md), encoding="utf-8")

    print(f"\n平均 {t['mean']} ms | P50 {t['p50']} | P95 {t['p95']} | P99 {t['p99']} | 最大 {t['max']}")
    print(f"分段：{summary['stages_ms']}")
    print(f"产物目录：{out}（json / csv / 报告）")
    return 0 if rows else 1


if __name__ == "__main__":
    raise SystemExit(main())
