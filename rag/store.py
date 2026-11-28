"""Qdrant 向量库访问 + Mongo 元数据：建库、写入、混合检索、问答日志。"""
from datetime import datetime

from pymongo import MongoClient
from qdrant_client import QdrantClient, models

from config import COLLECTION, EMBED_DIM, MONGO_DB, MONGO_URI, QDRANT_URL

client = QdrantClient(url=QDRANT_URL, timeout=15)
_mongo = MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000)
db = _mongo[MONGO_DB]


def init_collection(drop: bool = False) -> bool:
    """建 collection（1024 / COSINE）；drop=True 用于换模型后的全量重索引。"""
    if drop and client.collection_exists(COLLECTION):
        client.delete_collection(COLLECTION)
    created = not client.collection_exists(COLLECTION)
    if created:
        client.create_collection(
            collection_name=COLLECTION,
            vectors_config=models.VectorParams(size=EMBED_DIM, distance=models.Distance.COSINE),
        )
    # entities 是检索过滤字段，无索引时 Qdrant 会全量扫描，检索耗时从 3ms 抖到 90ms
    client.create_payload_index(
        collection_name=COLLECTION, field_name="entities",
        field_schema=models.PayloadSchemaType.KEYWORD,
    )
    return created


def collection_info() -> dict:
    if not client.collection_exists(COLLECTION):
        return {"exists": False, "size": 0, "distance": "", "points": 0}
    info = client.get_collection(COLLECTION)
    vectors = info.config.params.vectors
    return {
        "exists": True,
        "size": vectors.size,
        "distance": vectors.distance.name,
        "points": info.points_count or 0,
    }


def exists(chunk_id: int) -> bool:
    """幂等判断：点已存在即跳过，重复入库不增点数。"""
    points = client.retrieve(COLLECTION, ids=[chunk_id], with_payload=False, with_vectors=False)
    return bool(points)


def existing_ids() -> set[int]:
    """一次性拉全量点 ID：避免逐条 retrieve 产生上万次 HTTP 往返（引擎抖动时会整体阻塞）。"""
    ids: set[int] = set()
    offset = None
    while True:
        points, offset = client.scroll(
            collection_name=COLLECTION, limit=4096, offset=offset,
            with_payload=False, with_vectors=False,
        )
        ids.update(p.id for p in points)
        if offset is None:
            break
    return ids


UPSERT_BATCH = 256  # Qdrant 单请求 JSON 上限 32MB，全量 1 万块需分批，否则 400 拒绝


def upsert_chunks(chunks: list[dict]) -> int:
    for start in range(0, len(chunks), UPSERT_BATCH):
        batch = chunks[start:start + UPSERT_BATCH]
        client.upsert(
            collection_name=COLLECTION,
            points=[
                models.PointStruct(
                    id=c["chunk_id"],
                    vector=c["dense"],
                    payload={
                        "text": c["text"],
                        "source": c["source"],
                        "doc_id": c["doc_id"],
                        "section": c["section"],
                        "published": c["published"],
                        "evidence_level": c["evidence_level"],
                        "entities": c["entities"],
                    },
                )
                for c in batch
            ],
            wait=True,
        )
    return len(chunks)


def hybrid_search(dense: list[float], entities: list[str] | None = None, top_k: int = 10) -> tuple[list, bool]:
    """向量召回 + entities 精确过滤；实体过滤为空时降级纯向量，返回 (hits, 是否降级)。"""
    flt = None
    if entities:
        flt = models.Filter(should=[
            models.FieldCondition(key="entities", match=models.MatchValue(value=e)) for e in entities
        ])
    hits = client.query_points(
        collection_name=COLLECTION, query=dense,
        query_filter=flt, limit=top_k, with_payload=True,
    ).points
    if not hits and flt is not None:
        hits = client.query_points(
            collection_name=COLLECTION, query=dense, limit=top_k, with_payload=True,
        ).points
        return hits, True
    return hits, False


def count_points() -> int:
    info = collection_info()
    return info["points"] if info["exists"] else 0


def log_qa(record: dict) -> None:
    record = dict(record)
    record["created_at"] = datetime.now()
    try:
        db["qa_logs"].insert_one(record)
    except Exception:
        # 日志失败不影响问答主链路
        pass


def save_kb_state(stats: dict) -> None:
    try:
        db["kb_state"].replace_one({"_id": "last_sync"}, {"_id": "last_sync", **stats}, upsert=True)
    except Exception:
        pass


def load_kb_state() -> dict:
    try:
        doc = db["kb_state"].find_one({"_id": "last_sync"}) or {}
        doc.pop("_id", None)
        return doc
    except Exception:
        return {}
