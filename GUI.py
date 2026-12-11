"""FastAPI 演示服务：问答、健康检查、知识库同步、备份与初始化。"""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse
from pydantic import BaseModel

from backup.backup import last_status, run_backup
from config import (COLLECTION, EMBED_BACKEND, EMBED_DIM, EMBED_MODEL_DIR,
                    LLM_BASE_URL, LLM_MODEL)
from kb.auto_add import last_kb_stats, sync_once
from rag import embed, graph, ingest, store
from rag import answer_view
from rag.llm import mode_label, online
from rag.pipeline import rag_answer


@asynccontextmanager
async def lifespan(_app):
    try:
        store.init_collection()
    except Exception as exc:
        print(f"[startup] qdrant 未就绪: {exc}")
    yield


app = FastAPI(title="医药问答系统 · 方案 B", lifespan=lifespan)


class Ask(BaseModel):
    question: str


def check_embedding() -> dict:
    dim = embed.encode_health()
    return {"ok": dim == EMBED_DIM, "backend": EMBED_BACKEND,
            "model": EMBED_MODEL_DIR.name, "dim": dim, "expect_dim": EMBED_DIM}


def check_graph() -> dict:
    """图谱健康检查：Neo4j 未起或未建图时返回 ok=False，问答自动降级到向量链路。"""
    try:
        stats = graph.graph_stats()
        return {"ok": stats["diseases"] > 0, **stats}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@app.get("/")
def home():
    return FileResponse("web/index.html")


@app.get("/app")
def app_shell():
    """移动端 APP 壳：只依赖 /health、/demo/cases、/ask 三个接口。"""
    return FileResponse("mobile/index.html")


@app.get("/sw.js")
def service_worker():
    # Service Worker 必须由根路径下发，作用域才能覆盖整站
    return FileResponse("web/sw.js", media_type="application/javascript")


@app.get("/manifest.json")
def manifest():
    return FileResponse("web/manifest.json")


@app.get("/icon.png")
def icon():
    return FileResponse("web/icon.png")


@app.get("/icon-512.png")
def icon512():
    return FileResponse("web/icon-512.png")


@app.get("/health")
def health():
    info = store.collection_info()
    embedding = check_embedding()
    try:
        kb = answer_view.kb_stats()
    except Exception as exc:
        kb = {"error": f"{type(exc).__name__}: {exc}"}
    return {
        "service": "medqa-rag",
        "qdrant": {"ok": info["exists"], "collection": COLLECTION,
                   "size": info["size"], "distance": info["distance"], "points": info["points"]},
        "embedding": embedding,
        "graph": check_graph(),
        "kb": kb,
        "llm_api": {"base_url": LLM_BASE_URL, "model": LLM_MODEL,
                    "online": online(), "mode": mode_label()},
    }


@app.get("/demo/cases")
def cases():
    return ["风热感冒吃什么药", "感冒需要做什么检查", "怎么预防感冒",
            "布洛芬有哪些禁忌", "量子纠缠怎么影响股票", "孕妇胸闷气短怎么办"]


@app.post("/ask")
def ask(body: Ask):
    return rag_answer(body.question)


@app.post("/admin/init")
def admin_init():
    created = store.init_collection()
    return {"ok": True, "created": created, **store.collection_info()}


@app.post("/admin/graph/build")
def graph_build():
    """全量重建图谱（MERGE 幂等，重复调用不会让节点翻倍）。"""
    return graph.build()


@app.post("/admin/kb/sync")
def kb_sync():
    return sync_once()


@app.get("/admin/kb/stats")
def kb_stats():
    return last_kb_stats()


@app.post("/admin/kb/reindex")
def kb_reindex():
    return ingest.reindex()


@app.post("/admin/backup/run")
def backup_run():
    return run_backup()


@app.get("/admin/backup/status")
def backup_status():
    return last_status()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("GUI:app", host="0.0.0.0", port=8000)
