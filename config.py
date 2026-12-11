"""配置中心：所有连接串、路径、阈值只从这里取，禁止散落。"""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _env(key: str, default: str = "") -> str:
    value = os.getenv(key, default)
    return value.strip() if isinstance(value, str) else value


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(_env(key, str(default)))
    except ValueError:
        return default


def _env_bool(key: str, default: bool) -> bool:
    return _env(key, "true" if default else "false").lower() in {"1", "true", "yes", "on"}


def _abs(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else BASE_DIR / p


# 在线生成（只做答案生成）
LLM_BASE_URL = _env("LLM_BASE_URL", "")
LLM_API_KEY = _env("LLM_API_KEY", "")
LLM_MODEL = _env("LLM_MODEL", "")
MAX_TOKENS = _env_int("MAX_TOKENS", 400)
LLM_TIMEOUT = _env_int("LLM_TIMEOUT", 30)
# Mock 模式：无在线 Key 时用抽取式摘要兜底（只摘录检索片段原句，不生成新内容）
LLM_MOCK = _env_bool("LLM_MOCK", False)

# 本地 0.6B 向量模型：local = 进程内 ONNX 推理（默认）；ollama = 走 Ollama 兼容接口
EMBED_BACKEND = _env("EMBED_BACKEND", "local")
EMBED_MODEL_DIR = _abs(_env("EMBED_MODEL_DIR", "models/Qwen3-Embedding-0.6B-ONNX"))
OLLAMA_BASE_URL = _env("OLLAMA_BASE_URL", "http://localhost:11434/v1")
OLLAMA_API_KEY = _env("OLLAMA_API_KEY", "ollama")
EMBED_MODEL = _env("EMBED_MODEL", "qwen3-embedding:0.6b")
EMBED_BATCH = _env_int("EMBED_BATCH", 32)
# 文档编码批次数并行：实测 2 最优（1.18x），4 反而下降（1.11x），默认保持 2
EMBED_WORKERS = _env_int("EMBED_WORKERS", 2)
EMBED_MAX_LEN = _env_int("EMBED_MAX_LEN", 512)
EMBED_THREADS = _env_int("EMBED_THREADS", 0)
EMBED_DIM = _env_int("EMBED_DIM", 1024)

# 存储
QDRANT_URL = _env("QDRANT_URL", "http://localhost:6333")
COLLECTION = _env("COLLECTION", "medqa_chunks")
MONGO_URI = _env("MONGO_URI", "mongodb://medical:medical_dev_pwd@localhost:27017/medical?authSource=admin")
MONGO_DB = _env("MONGO_DB", "medical")

# 图谱（方案 B 的图谱层，与向量层互为兜底）
NEO4J_URI = _env("NEO4J_URI", "bolt://localhost:7688")
NEO4J_USER = _env("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = _env("NEO4J_PASSWORD", "medical_dev_pwd")
GRAPH_FILE = _abs(_env("GRAPH_FILE", "data/structured/疾病结构化数据_症状药物检查.jsonl"))
# Wikidata 疾病-药物补充关系（部分疾病在百科数据里只有 1-2 种药，靠这层补齐）
WIKIDATA_FILE = _abs(_env("WIKIDATA_FILE", "data/wikidata/disease_drug_wikidata.jsonl"))

# 检索与生成
RAG_MIN_SCORE = _env_float("RAG_MIN_SCORE", 0.25)
RAG_CLARIFY_SCORE = _env_float("RAG_CLARIFY_SCORE", 0.50)
RAG_TOP_K = _env_int("RAG_TOP_K", 10)
RAG_TOP_N = _env_int("RAG_TOP_N", 4)

# 路径（容器内与宿主机均以项目根为基准）
DATA_DIR = _abs(_env("DATA_DIR", "data"))
INBOX_DIR = DATA_DIR / "inbox"
CORPUS_DIR = DATA_DIR / "corpus"
DICT_PATH = _abs(_env("DICT_PATH", "resource/dict/entity_dict.json"))
LOG_DIR = _abs(_env("LOG_DIR", "logs"))
BACKUP_DIR = _abs(_env("BACKUP_DIR", "backups"))

# 自动化
KB_SYNC_INTERVAL_MIN = _env_int("KB_SYNC_INTERVAL_MIN", 10)
KB_REQUIRE_REVIEW = _env_bool("KB_REQUIRE_REVIEW", False)
KB_ENABLE_WATCHDOG = _env_bool("KB_ENABLE_WATCHDOG", True)
BACKUP_CRON_HOUR = _env_int("BACKUP_CRON_HOUR", 2)
BACKUP_DRY_RUN = _env_bool("BACKUP_DRY_RUN", True)
BACKUP_REPO = _env("BACKUP_REPO", "")
# 备份推独立分支，避免与代码分支（main / scheme-b）互相覆盖
BACKUP_BRANCH = _env("BACKUP_BRANCH", "backup-b")
# 只从运行环境注入，不写进仓库与 .git/config
BACKUP_TOKEN = _env("BACKUP_TOKEN", "")
BACKUP_SSH_KEY = os.getenv("BACKUP_SSH_KEY", "")

# 服务
API_HOST = _env("API_HOST", "0.0.0.0")
API_PORT = _env_int("API_PORT", 8000)

# 宿主端口映射（与方案 A 并行运行时改这里，避免冲突）
HOST_API_PORT = _env_int("HOST_API_PORT", 8000)
HOST_QDRANT_PORT = _env_int("HOST_QDRANT_PORT", 6333)
HOST_OLLAMA_PORT = _env_int("HOST_OLLAMA_PORT", 11434)

for _d in (DATA_DIR, INBOX_DIR, CORPUS_DIR, DICT_PATH.parent, LOG_DIR, BACKUP_DIR):
    _d.mkdir(parents=True, exist_ok=True)
