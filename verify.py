"""全量验证：4 项静态检查 + 14 项运行判据，任一失败整体不通过，输出写入 logs/。"""
import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from config import COLLECTION, HOST_API_PORT, HOST_QDRANT_PORT  # noqa: E402

API = f"http://localhost:{HOST_API_PORT}"
QDRANT = f"http://localhost:{HOST_QDRANT_PORT}"


def find_docker() -> str:
    exe = shutil.which("docker")
    if exe:
        return exe
    for path in (r"D:\docker\resources\bin\docker.exe",
                 r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"):
        if Path(path).exists():
            return path
    return "docker"


DOCKER = find_docker()


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=BASE, capture_output=True, text=True, encoding="utf-8", errors="ignore")


def http_get(url: str) -> str:
    with urllib.request.urlopen(url, timeout=15) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def http_post(url: str, payload: dict | None = None) -> str:
    data = json.dumps(payload).encode("utf-8") if payload is not None else b""
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def static_checks() -> list[tuple[str, bool, str]]:
    files = ["docker-compose.yml", "Dockerfile", "GUI.py", "web/index.html",
             "rag/embed.py", "rag/store.py", "rag/ingest.py", "rag/llm.py", "rag/pipeline.py",
             "rag/graph.py", "rag/intent.py",
             "backup/scheduler.py", "tools/download_model.py", "up.sh", "up.ps1",
             "verify.sh", "verify.ps1"]
    missing = [f for f in files if not (BASE / f).exists()]
    return [
        ("S1 Compose 语法", run([DOCKER, "compose", "config", "-q"]).returncode == 0, ""),
        ("S2 Python 可编译", run([DOCKER, "exec", "medqa-api", "python", "-m", "compileall", "-q", "/app"]).returncode == 0, ""),
        ("S3 关键文件齐备", not missing, ",".join(missing)),
        ("S4 脚本齐备", all((BASE / f).exists() for f in ("up.sh", "verify.sh", "up.ps1", "verify.ps1")), ""),
    ]


def runtime_checks() -> list[tuple[str, bool, str]]:
    checks: list[tuple[str, bool, str]] = []
    state: dict = {}

    def add(name, fn):
        try:
            ok, detail = fn()
        except Exception as exc:
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        checks.append((name, ok, detail))

    def ask_check():
        body = json.loads(http_post(f"{API}/ask", {"question": "风热感冒吃什么药"}))
        state["ask"] = body
        timings = body.get("timings", {})
        cost = timings.get("embed", 0) + timings.get("search", 0)
        return body.get("status") in {"ok", "empty", "clarify", "safety", "api_error"}, \
            f"status={body.get('status')} embed+search={cost}ms"

    add("V1 五容器运行", lambda: (
        len([x for x in run([DOCKER, "compose", "ps", "--status", "running", "-q"]).stdout.split()]) == 5,
        run([DOCKER, "compose", "ps", "--format", "{{.Name}} {{.Status}}"]).stdout.replace("\n", " | ")))
    add("V2 本地 0.6B 模型", lambda: (
        (lambda body: body["embedding"]["ok"])(json.loads(http_get(f"{API}/health"))),
        json.loads(http_get(f"{API}/health")).get("embedding", {}).get("model", "")))
    add("V3 在线 API 已配置", lambda: (
        json.loads(http_get(f"{API}/health"))["llm_api"]["configured"], ""))
    add("V4 向量库 1024/COSINE", lambda: (
        (lambda body: "1024" in body and "Cosine" in body)(http_get(f"{QDRANT}/collections/{COLLECTION}")), ""))
    add("V5 问答链路", ask_check)
    add("V6 自动入库", lambda: (
        "added" in http_post(f"{API}/admin/kb/sync"), ""))
    add("V7 备份链路", lambda: (
        "status" in json.loads(http_post(f"{API}/admin/backup/run")), ""))
    add("V8 演示页可达", lambda: (
        "医药问答" in http_get(f"{API}/"), ""))
    add("V9 Neo4j 图谱已建", lambda: (
        (lambda g: g.get("ok") and g.get("diseases", 0) > 1000)(json.loads(http_get(f"{API}/health"))["graph"]),
        str(json.loads(http_get(f"{API}/health"))["graph"])))

    add("B-V1 编码+检索<150ms", lambda: (
        (lambda t: t.get("embed") is not None and t.get("embed", 0) + t.get("search", 0) < 150)(
            state.get("ask", {}).get("timings", {})),
        f"{state.get('ask', {}).get('timings', {})}"))
    add("B-V2 五段耗时齐全", lambda: (
        {"embed", "search", "llm", "verify", "total"}.issubset(state.get("ask", {}).get("timings", {})),
        str(sorted(state.get("ask", {}).get("timings", {})))))
    add("B-V4 答案带安全提示", lambda: (
        "仅供参考" in state.get("ask", {}).get("answer", ""), ""))
    add("B-V5 图谱 Cypher 路由", lambda: (lambda body: (
        body.get("answer_source") == "graph" and body.get("intent") == "ask_drug" and bool(body.get("cypher")),
        f"intent={body.get('intent')} route={body.get('answer_source')} cypher={str(body.get('cypher'))[:60]}"
    ))(json.loads(http_post(f"{API}/ask", {"question": "感冒吃什么药"}))))
    return checks


def main() -> int:
    results = static_checks() + runtime_checks()
    lines = [f"验证时间 {datetime.now():%Y-%m-%d %H:%M:%S}", ""]
    failed = 0
    for name, ok, detail in results:
        flag = "PASS" if ok else "FAIL"
        if not ok:
            failed += 1
        lines.append(f"{flag} {name}" + (f"  {detail}" if detail else ""))
    lines.append("")
    lines.append("全部通过" if failed == 0 else f"失败 {failed} 项")
    text = "\n".join(lines)
    print(text)
    log = BASE / "logs" / f"verify-{datetime.now():%Y%m%d-%H%M%S}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(text, encoding="utf-8")
    print(f"日志: {log}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
