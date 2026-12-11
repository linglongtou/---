"""采集：带 UA / 超时 / 状态码 / 编码探测 / 异常保护的网页抓取，支持本地语料离线采集。"""
import logging
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import requests
from pymongo import MongoClient, ASCENDING

import config

logger = logging.getLogger("crawler")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MedQA-Crawler/1.0)"}


def fetch_html(url: str, timeout: int = 10):
    """请求失败、状态码非 200、异常均返回 None，保证采集流程不中断。"""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout)
        if resp.status_code != 200:
            logger.warning("fetch failed status=%s url=%s", resp.status_code, url)
            return None
        resp.encoding = resp.apparent_encoding
        return resp.text
    except requests.RequestException as exc:
        logger.warning("fetch exception url=%s err=%s", url, exc)
        return None
    except Exception as exc:  # 编码异常等兜底
        logger.warning("fetch unknown err url=%s err=%s", url, exc)
        return None


def load_local(path: Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        logger.warning("read local failed path=%s err=%s", path, exc)
        return ""


def collect_sources(urls=None) -> list:
    """采集入口：给 URL 走网络，否则扫 data/corpus 下的本地语料。"""
    docs = []
    for url in urls or []:
        html = fetch_html(url)
        if html:
            docs.append({"url": url, "source": urlparse(url).netloc or "web", "html": html})
    if urls:
        return docs

    for path in sorted(config.CORPUS_DIR.rglob("*")):
        if path.suffix.lower() not in {".html", ".htm", ".json", ".txt", ".md"}:
            continue
        html = load_local(path)
        if not html:
            continue
        rel = path.relative_to(config.BASE_DIR).as_posix()
        docs.append({"url": f"local://{rel}", "source": "本地语料", "html": html})
    return docs


def save_raw(records: list) -> int:
    """原始集合永久保留，url 唯一键 + $set + upsert，重复采集不新增文档。"""
    if not records:
        return 0
    client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)
    col = client[config.MONGO_DB]["raw_disease"]
    col.create_index([("url", ASCENDING)], unique=True)
    saved = 0
    today = date.today().isoformat()
    for record in records:
        doc = {
            "name": record.get("name", ""),
            "desc": record.get("desc", ""),
            "symptom": record.get("symptom", []),
            "drug": record.get("drug", []),
            "check": record.get("check", []),
            "prevent": record.get("prevent", []),
            "url": record.get("url", ""),
            "source": record.get("source", ""),
            "date": record.get("date") or today,
        }
        col.update_one({"url": doc["url"]}, {"$set": doc}, upsert=True)
        saved += 1
    client.close()
    return saved
