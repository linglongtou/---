"""演示服务：网页 / PWA / 移动端 APP 共用的 HTTP 接口。"""
import logging
import uuid
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

import config
from build_graph import diagnose_and_fix, graph_stats
from kb import auto_add, question_bank

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler(config.LOG_DIR / "app.log", encoding="utf-8")],
)
logger = logging.getLogger("GUI")

app = FastAPI(title="医药知识图谱问答系统 · 方案A", version="1.0")
WEB_DIR = config.BASE_DIR / "web"
_qa = None


def qa():
    global _qa
    if _qa is None:
        from qa_service import MedicalQA

        _qa = MedicalQA()
    return _qa


class Question(BaseModel):
    question: str
    # 可选会话标识：不传则由服务端生成并随响应返回，前端据此串联多轮
    session_id: str | None = None


class ApproveBody(BaseModel):
    doc_id: str


@app.on_event("startup")
def on_startup():
    if config.KB_ENABLE_WATCHDOG:
        auto_add.start_background()
    logger.info("service started on %s:%s", config.API_HOST, config.API_PORT)


@app.get("/")
def index():
    return FileResponse(WEB_DIR / "index.html", media_type="text/html")


@app.get("/manifest.json")
def manifest():
    return FileResponse(WEB_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/mobile")
def mobile_app():
    """移动端最小壳：WebView 直接加载，调用 /health /demo/cases /ask 三个接口。"""
    return FileResponse(config.BASE_DIR / "mobile" / "index.html", media_type="text/html")


@app.get("/icon.svg")
def icon():
    return FileResponse(WEB_DIR / "icon.svg", media_type="image/svg+xml")


@app.get("/icon-192.png")
def icon_192():
    return FileResponse(WEB_DIR / "icon-192.png", media_type="image/png")


@app.get("/icon-512.png")
def icon_512():
    return FileResponse(WEB_DIR / "icon-512.png", media_type="image/png")


@app.get("/sw.js")
def service_worker():
    """Service Worker 必须从根路径提供，且不能被浏览器长期缓存。"""
    return FileResponse(WEB_DIR / "sw.js", media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@app.get("/health")
def health():
    result = qa().health()
    result["api"] = True
    result["graph"] = graph_stats() if result.get("neo4j") else {}
    try:
        from corpus import count as corpus_count

        result["corpus"] = {"qa_pairs": corpus_count()}
    except Exception as exc:  # 语料库不可用时不影响主链路健康判定
        result["corpus"] = {"qa_pairs": 0, "error": str(exc)}
    try:
        from structured import count as structured_count

        result["structured"] = {"diseases": structured_count()}
    except Exception as exc:
        result["structured"] = {"diseases": 0, "error": str(exc)}
    return result


@app.post("/ask")
def ask(body: Question):
    session_id = body.session_id or uuid.uuid4().hex[:12]
    return qa().answer(body.question, debug=True, session_id=session_id)


@app.get("/demo/cases")
def demo_cases():
    return {
        "cases": [
            {"type": "正常·用药", "question": "风热感冒吃什么药", "expect": "ok"},
            {"type": "正常·症状", "question": "感冒有哪些症状", "expect": "ok"},
            {"type": "正常·检查", "question": "感冒需要做什么检查", "expect": "ok"},
            {"type": "正常·预防", "question": "怎么预防感冒", "expect": "ok"},
            {"type": "空结果", "question": "量子纠缠怎么影响股票", "expect": "empty"},
            {"type": "低置信度", "question": "那个东西能不能吃", "expect": "clarify"},
            {"type": "高风险", "question": "孕妇胸闷气短怎么办", "expect": "safety"},
            {"type": "待扩展", "question": "感冒和高血压的药能一起吃吗", "expect": "unsupported"},
        ]
    }


@app.get("/admin/graph/stats")
def admin_graph_stats():
    return graph_stats()


@app.post("/admin/graph/diagnose")
def admin_graph_diagnose():
    return diagnose_and_fix()


@app.post("/admin/kb/sync")
def admin_kb_sync():
    return auto_add.sync_once()


@app.get("/admin/kb/stats")
def admin_kb_stats():
    data = auto_add.latest_stats()
    data["question_bank"] = question_bank.count()
    return data


@app.get("/admin/corpus/stats")
def admin_corpus_stats():
    """已采集问答语料（10,000 条）概览，用于证明数据已入库并参与训练。"""
    import corpus

    return corpus.stats()


@app.get("/admin/structured/stats")
def admin_structured_stats():
    """结构化疾病数据（8,807 条）覆盖度：症状/药物/检查各有多少疾病有值。"""
    import structured

    return structured.stats()


@app.post("/admin/kb/approve")
def admin_kb_approve(body: ApproveBody):
    return {"ok": auto_add.approve(body.doc_id)}


@app.get("/admin/qa/regress")
def admin_qa_regress():
    return qa().regress()


@app.post("/admin/backup/run")
def admin_backup_run():
    from backup import backup as backup_mod

    return backup_mod.run_backup()


@app.get("/admin/backup/status")
def admin_backup_status():
    from backup import backup as backup_mod

    return backup_mod.status()


@app.get("/admin/bootstrap")
def admin_bootstrap():
    path = config.LOG_DIR / "bootstrap.json"
    if path.exists():
        return JSONResponse(content=__import__("json").loads(path.read_text(encoding="utf-8")))
    return {"ok": False, "reason": "bootstrap not finished"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=config.API_HOST, port=config.API_PORT)
