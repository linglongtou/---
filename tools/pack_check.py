"""包内自检：不依赖 Docker，确认「这个包换到别人机器上能不能起来」。

只做静态与数据层面检查，回答三个问题：
1. 必需的代码文件在不在（防打包漏目录：kb/、backup/、rag/ 任一缺失都直接 FAIL）
2. 每个 .py 能不能编译、本地 import 引用的模块文件是否存在
3. compose 挂载的目录、数据文件、条数是否符合预期

用法：python tools/pack_check.py
"""
import ast
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

# 顶层必需文件
TOP_FILES = ("config.py", "GUI.py", "Dockerfile", "docker-compose.yml", ".env.example",
             "verify.py", "NOTES.md", "docs/方案.md", "up.sh", "up.ps1", "verify.sh", "verify.ps1")
# 必需模块目录及其中必须存在的文件
MODULE_FILES = {
    "rag": ("pipeline.py", "embed.py", "ingest.py", "store.py", "graph.py", "drugs.py",
            "intent.py", "llm.py", "answer_view.py", "synonyms.py", "lexicon.py", "__init__.py"),
    "kb": ("auto_add.py", "__init__.py"),
    "backup": ("backup.py", "scheduler.py", "sensitive.py", "__init__.py"),
    "web": ("index.html", "sw.js", "manifest.json"),
    "mobile": ("index.html",),
    "resource": ("dict/entity_dict.json",),
    "tools": ("download_model.py", "batch_ingest.py", "build_graph.py", "crawl_drug_labels.py"),
}
# 数据文件与最小条数（最小可运行集的口径）
DATA_FILES = {
    "data/drugs/drug_labels.jsonl": 1500,
    "data/drugs/brand_map.json": 50,
    "data/structured/疾病结构化数据_症状药物检查.jsonl": 8000,
}
# compose 里 bind mount 的宿主目录必须存在
MOUNT_DIRS = ("data", "models", "resource", "logs", "backups")


def check_files() -> list[tuple[str, bool, str]]:
    out = []
    miss_top = [f for f in TOP_FILES if not (BASE / f).exists()]
    out.append(("P1 顶层文件", not miss_top, ",".join(miss_top)))

    miss_mod, counts = [], []
    for mod, files in MODULE_FILES.items():
        for f in files:
            if not (BASE / mod / f).exists():
                miss_mod.append(f"{mod}/{f}")
        counts.append(f"{mod}:{len(files)}")
    out.append(("P2 模块文件", not miss_mod, ",".join(miss_mod) or " ".join(counts)))
    return out


def check_compile() -> list[tuple[str, bool, str]]:
    bad = []
    total = 0
    for p in BASE.rglob("*.py"):
        if ".venv" in p.parts or "__pycache__" in p.parts:
            continue
        total += 1
        try:
            compile(p.read_text(encoding="utf-8"), str(p), "exec")
        except SyntaxError as exc:
            bad.append(f"{p.relative_to(BASE)}:{exc.lineno}")
    return [("P3 Python 可编译", not bad, f"{total} 个文件" + (f" 失败 {','.join(bad)}" if bad else ""))]


def check_imports() -> list[tuple[str, bool, str]]:
    """本地包（rag/kb/backup）的 import 必须能找到对应文件，防止漏打包。"""
    missing = []
    for p in BASE.rglob("*.py"):
        if ".venv" in p.parts or "__pycache__" in p.parts:
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                # from rag import llm 这种形式：模块本身或「模块.名字」任一可解析即可
                names = [node.module] + [f"{node.module}.{a.name}" for a in node.names if a.name != "*"]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            if not names:
                continue
            roots = {n.split(".")[0] for n in names}
            if not roots & set(MODULE_FILES):
                continue
            if any((BASE / Path(*n.split("."))).with_suffix(".py").exists()
                   or (BASE / Path(*n.split(".")) / "__init__.py").exists() for n in names):
                continue
            missing.append(f"{p.relative_to(BASE)} → {names[0]}")
    return [("P4 本地 import 可解析", not missing, "; ".join(sorted(set(missing))[:6]))]


def check_data() -> list[tuple[str, bool, str]]:
    out = []
    for rel, least in DATA_FILES.items():
        path = BASE / rel
        if not path.exists():
            out.append((f"P5 {rel}", False, "文件缺失"))
            continue
        if path.suffix == ".jsonl":
            n = sum(1 for line in path.open(encoding="utf-8") if line.strip())
            out.append((f"P5 {rel.split('/')[-1]}", n >= least, f"{n} 条（下限 {least}）"))
        else:
            try:
                items = json.loads(path.read_text(encoding="utf-8")).get("items", [])
                out.append((f"P5 {rel.split('/')[-1]}", len(items) >= least, f"{len(items)} 条（下限 {least}）"))
            except (json.JSONDecodeError, AttributeError) as exc:
                out.append((f"P5 {rel.split('/')[-1]}", False, f"解析失败 {exc}"))
    miss = [d for d in MOUNT_DIRS if not (BASE / d).is_dir()]
    out.append(("P6 挂载目录", not miss, ",".join(miss)))
    return out


def main() -> int:
    results = check_files() + check_compile() + check_imports() + check_data()
    failed = 0
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'} {name}" + (f"  {detail}" if detail else ""))
        failed += 0 if ok else 1
    print("")
    print("全部通过" if failed == 0 else f"失败 {failed} 项：这个包换机器起不来，先补齐再提交")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
