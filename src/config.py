"""配置中心：所有连接串、路径、阈值只从这里取，禁止在业务代码里硬编码。"""
import os
from pathlib import Path

from dotenv import load_dotenv

# 代码位于 src/，项目根在上一级；数据、模型、资源目录都相对项目根
BASE_DIR = Path(__file__).resolve().parent.parent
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


# 数据库
MONGO_URI = _env("MONGO_URI", "mongodb://medical:medical_dev_pwd@localhost:27017/medical?authSource=admin")
MONGO_DB = _env("MONGO_DB", "medical")
NEO4J_URI = _env("NEO4J_URI", "bolt://localhost:7687")
NEO4J_USER = _env("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = _env("NEO4J_PASSWORD", "medical_dev_pwd")

# 路径（容器内与宿主机均以项目根为基准）
DATA_DIR = BASE_DIR / _env("DATA_DIR", "data")
INBOX_DIR = DATA_DIR / "inbox"
CORPUS_DIR = DATA_DIR / "corpus"
QA_CORPUS_PATH = BASE_DIR / _env("QA_CORPUS_PATH", "data/corpus_qa/医药问答数据集_10000条.jsonl")
STRUCTURED_KG_PATH = BASE_DIR / _env("STRUCTURED_KG_PATH", "data/structured/疾病结构化数据_症状药物检查.jsonl")
MODEL_DIR = BASE_DIR / _env("MODEL_DIR", "models/medical_ner_cls")
MODEL_PATH = BASE_DIR / _env("MODEL_PATH", "models/medical_ner_cls/best_model.pt")
DICT_PATH = BASE_DIR / _env("DICT_PATH", "resource/dict/entity_dict.json")
ASSET_DIR = BASE_DIR / "resource"
LOG_DIR = BASE_DIR / _env("LOG_DIR", "logs")
BACKUP_DIR = BASE_DIR / "backups"

# 问答参数
CONF_THRESHOLD = _env_float("CONF_THRESHOLD", 0.75)
INTENT_CONF_THRESHOLD = _env_float("INTENT_CONF_THRESHOLD", 0.60)
MAX_SEQ_LEN = _env_int("MAX_SEQ_LEN", 32)

# 知识库自动入库
KB_SYNC_INTERVAL_MIN = _env_int("KB_SYNC_INTERVAL_MIN", 10)
KB_REQUIRE_REVIEW = _env_bool("KB_REQUIRE_REVIEW", False)
KB_ENABLE_WATCHDOG = _env_bool("KB_ENABLE_WATCHDOG", True)

# 备份
BACKUP_CRON_HOUR = _env_int("BACKUP_CRON_HOUR", 2)
BACKUP_DRY_RUN = _env_bool("BACKUP_DRY_RUN", True)
BACKUP_REPO = _env("BACKUP_REPO", "")
BACKUP_BRANCH = _env("BACKUP_BRANCH", "backup")
BACKUP_WORKDIR = BASE_DIR / _env("BACKUP_WORKDIR", "backups/workdir")

# 服务
API_HOST = _env("API_HOST", "0.0.0.0")
API_PORT = _env_int("API_PORT", 8000)
TRAIN_EPOCHS = _env_int("TRAIN_EPOCHS", 20)
TRAIN_BATCH_SIZE = _env_int("TRAIN_BATCH_SIZE", 32)
TRAIN_LR = _env_float("TRAIN_LR", 1e-3)
CORPUS_TRAIN_MAX = _env_int("CORPUS_TRAIN_MAX", 1200)

for _d in (DATA_DIR, INBOX_DIR, CORPUS_DIR, MODEL_DIR, DICT_PATH.parent, LOG_DIR, BACKUP_DIR):
    _d.mkdir(parents=True, exist_ok=True)
