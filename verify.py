"""全量验证：8 项主判据 + 静态检查，输出 PASS/FAIL 并写 logs/verify-<时间戳>.log。"""
import argparse
import json
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import config

API = f"http://localhost:{config.API_PORT}"
results = []


def report(name: str, ok: bool, detail: str = ""):
    results.append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def http_json(path: str, method: str = "GET", payload: dict = None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_containers(flag: str):
    report("1 容器健康", flag == "1", "由启动脚本执行 docker compose ps 判定" if flag == "1" else "容器状态未通过")


def check_databases():
    from pymongo import MongoClient
    from neo4j import GraphDatabase

    ok = True
    detail = []
    try:
        client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=3000)
        db = client[config.MONGO_DB]
        for name in ("raw_disease", "clean_disease", "qa_logs"):
            db[name].insert_one({"__verify__": 1, "time": datetime.now().isoformat()})
            db[name].delete_one({"__verify__": 1})
        ok = ok and db.command("ping")["ok"] == 1
        detail.append("mongo ok")
        client.close()
    except Exception as exc:
        ok = False
        detail.append(f"mongo fail: {exc}")
    try:
        driver = GraphDatabase.driver(config.NEO4J_URI, auth=(config.NEO4J_USER, config.NEO4J_PASSWORD))
        with driver.session() as session:
            session.run("RETURN 1").consume()
        driver.close()
        detail.append("neo4j ok")
    except Exception as exc:
        ok = False
        detail.append(f"neo4j fail: {exc}")
    report("2 数据库连通", ok, "；".join(detail))


def check_graph():
    from build_graph import build_from_clean, graph_stats, get_driver
    from pymongo import MongoClient

    stats = graph_stats()
    ok = stats["total_nodes"] > 0 and stats["total_relations"] > 0
    detail = [f"nodes={stats['total_nodes']}", f"rels={stats['total_relations']}"]

    driver = get_driver()
    with driver.session() as session:
        constraints = session.run("SHOW CONSTRAINTS YIELD name, labelsOrTypes RETURN count(*) AS c").single()["c"]
        invalid = session.run(
            "MATCH (a)-[r]->(b) WHERE NOT a:Disease RETURN count(r) AS c"
        ).single()["c"]
    driver.close()
    ok = ok and constraints >= 5 and invalid == 0
    detail += [f"constraints={constraints}", f"非Disease起点关系={invalid}"]

    # 全量重跑建图不翻倍
    client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=3000)
    records = []
    for name in ("clean_disease", "clean_kb"):
        records.extend(client[config.MONGO_DB][name].find({}, {"_id": 0}))
    client.close()
    before = graph_stats()["total_nodes"]
    build_from_clean(records)
    after = graph_stats()["total_nodes"]
    ok = ok and before == after
    detail.append(f"重跑节点 {before}->{after}")
    report("3 图谱完整性", ok, "；".join(detail))


def check_regression():
    from qa_service import MedicalQA

    result = MedicalQA().regress()
    report("4 问答回归", result["ok"],
           f"抽样通过 {result['passed']}/{result['total']} ({result['pass_rate']*100:.1f}%) "
           f"题库总数 {result.get('bank_total', result['total'])} 目标≥95%")


def check_fallbacks():
    cases = {
        "ok": "风热感冒吃什么药",
        "empty": "量子纠缠怎么影响股票",
        "safety": "孕妇胸闷气短怎么办",
        "clarify": "那个东西能不能吃",
    }
    got = {}
    for expect, question in cases.items():
        resp = http_json("/ask", "POST", {"question": question})
        got[expect] = resp.get("status")
        ok = resp.get("status") == expect
        report(f"5 安全兜底·{expect}", ok, f"{question} -> {resp.get('status')}")
    report("5 安全兜底（合计）", all(got[k] == k for k in cases), json.dumps(got, ensure_ascii=False))


def _reset_demo_disease(name="急性支气管炎"):
    from neo4j import GraphDatabase
    from pymongo import MongoClient

    driver = GraphDatabase.driver(config.NEO4J_URI, auth=(config.NEO4J_USER, config.NEO4J_PASSWORD))
    with driver.session() as session:
        session.run("MATCH (d:Disease {name:$name}) DETACH DELETE d", name=name).consume()
        session.run("MATCH (n {name:$name}) DETACH DELETE n", name=name).consume()
    driver.close()
    client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=3000)
    db = client[config.MONGO_DB]
    db["kb_index"].delete_many({"path": "demo_add.md"})
    db["clean_kb"].delete_many({"name": name})
    db["raw_kb"].delete_many({"name": name})
    db["question_bank"].delete_many({"entity": name})
    client.close()


def check_auto_ingest():
    import kb.auto_add as auto_add
    from build_graph import graph_stats
    from kb.question_bank import count as qb_count

    _reset_demo_disease()
    source = config.DATA_DIR / "demo_add.md"
    target = config.INBOX_DIR / "demo_add.md"
    before = graph_stats()
    before_q = qb_count()
    shutil.copy2(source, target)
    first = auto_add.sync_once()
    mid = graph_stats()
    mid_q = qb_count()
    second = auto_add.sync_once()
    after = graph_stats()
    after_q = qb_count()
    ok = (first["added"] >= 1 and mid["total_nodes"] > before["total_nodes"] and mid_q > before_q
          and second["added"] == 0 and after["total_nodes"] == mid["total_nodes"] and after_q == mid_q)
    report("6 自动入库", ok,
           f"首次added={first['added']} questions={first['questions']} 节点{before['total_nodes']}->{mid['total_nodes']}；"
           f"二次added={second['added']} 节点{mid['total_nodes']}->{after['total_nodes']} 题库{mid_q}->{after_q}")
    target.unlink(missing_ok=True)


def check_backup():
    from backup import backup as backup_mod

    result = backup_mod.run_backup()
    package = result.get("package")
    ok = result.get("status") in {"dry_run", "pushed"} and not result.get("hits") and bool(package)
    exists = bool(package) and (config.BASE_DIR / package).exists()
    report("7 备份与敏感扫描", ok and exists, f"status={result.get('status')} files={result.get('files')} hits={len(result.get('hits') or [])} package={package}")


def check_demo():
    ok = True
    detail = []
    for path in ("/", "/manifest.json", "/demo/cases", "/health"):
        try:
            if path == "/health":
                http_json(path)
            else:
                with urllib.request.urlopen(API + path, timeout=15):
                    pass
            detail.append(f"{path} ok")
        except Exception as exc:
            ok = False
            detail.append(f"{path} fail:{exc}")
    try:
        a = http_json("/ask", "POST", {"question": "风热感冒吃什么药"})
        b = http_json("/ask", "POST", {"question": "风热感冒吃什么药"})
        same = a["answer"] == b["answer"] and a["status"] == b["status"]
        ok = ok and same
        detail.append(f"/ask 两次一致={same}")
    except Exception as exc:
        ok = False
        detail.append(f"/ask fail:{exc}")
    report("8 演示可达", ok, "；".join(detail))


def check_static():
    ok = True
    detail = []
    try:
        proc = subprocess.run([sys.executable, "-m", "compileall", "-q", "."], cwd=str(config.BASE_DIR), capture_output=True, text=True)
        ok = ok and proc.returncode == 0
        detail.append(f"S2 compileall rc={proc.returncode}")
    except Exception as exc:
        ok = False
        detail.append(f"S2 fail:{exc}")
    required = ["docker-compose.yml", "Dockerfile", "GUI.py", "web/index.html", "crawler.py", "clean.py",
                "build_graph.py", "train.py", "qa_service.py", "kb/auto_add.py", "backup/backup.py",
                "up.sh", "up.ps1", "verify.sh", "verify.ps1"]
    missing = [f for f in required if not (config.BASE_DIR / f).exists()]
    ok = ok and not missing
    detail.append("S3 缺失=" + (",".join(missing) if missing else "无"))
    report("S 静态检查", ok, "；".join(detail))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--containers-ok", default="0")
    args = parser.parse_args()

    started = time.time()
    check_containers(args.containers_ok)
    check_databases()
    check_graph()
    check_regression()
    check_fallbacks()
    check_auto_ingest()
    check_backup()
    check_demo()
    check_static()

    failed = [r for r in results if not r["ok"]]
    summary = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "duration_s": round(time.time() - started, 1),
        "total": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "results": results,
    }
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = config.LOG_DIR / f"verify-{datetime.now().strftime('%Y%m%d-%H%M%S')}.log"
    with log_path.open("w", encoding="utf-8") as f:
        f.write(json.dumps(summary, ensure_ascii=False, indent=2))
    _collect_evidence(log_path)
    print(f"\n结果：{summary['passed']}/{summary['total']} 通过，耗时 {summary['duration_s']}s，日志 {log_path.name}")
    sys.exit(0 if not failed else 1)


def _collect_evidence(log_path: Path):
    """把验证日志、同步日志与备份报告归档到 evidence/。"""
    evidence = config.BASE_DIR / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    shutil.copy2(log_path, evidence / log_path.name)
    kb_log = config.LOG_DIR / "kb-sync.log"
    if kb_log.exists():
        shutil.copy2(kb_log, evidence / "kb-sync.log")
    status_path = config.LOG_DIR / "backup_status.json"
    if status_path.exists():
        (evidence / "backup-report.txt").write_text(status_path.read_text(encoding="utf-8"), encoding="utf-8")


if __name__ == "__main__":
    main()
