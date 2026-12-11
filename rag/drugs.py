"""药品说明书库：按药品名检索说明书条目，供药物表格与说明书证据使用。

数据来自 tools/crawl_drug_labels.py（中国医药信息查询平台，dayi.org.cn）。
只做「按名字查说明书」，不做药品推荐逻辑；查不到就是查不到，不用模型编。
"""
import json
import logging
import threading
from pathlib import Path

from config import BASE_DIR

logger = logging.getLogger("rag.drugs")

LABEL_PATH = BASE_DIR / "data" / "drugs" / "drug_labels.jsonl"
BRAND_PATH = BASE_DIR / "data" / "drugs" / "brand_map.json"
# 太短的说明书只剩药名和半句适应症，向量检索没有区分度，只保留结构化直答
LABEL_MIN_CHARS = 180
# 超过这个长度按「适应症+用法 / 禁忌+注意」拆两段，长说明书一个向量装不下多个主题
LABEL_SPLIT_CHARS = 520

_ROWS: dict[str, dict] = {}
_ORDER: list[str] = []
_LOADED = False
_LOCK = threading.Lock()
_RAW = 0
_CLEAN = 0
_BRANDS: dict[str, dict] | None = None


def _brand_map() -> dict[str, dict]:
    """商品名对照表：通用名 → {brand, maker}，文件缺失时返回空表。"""
    global _BRANDS
    if _BRANDS is not None:
        return _BRANDS
    _BRANDS = {}
    try:
        data = json.loads(BRAND_PATH.read_text(encoding="utf-8"))
        for item in data.get("items") or []:
            generic = (item.get("generic") or "").strip()
            if generic:
                _BRANDS[generic] = item
    except (OSError, json.JSONDecodeError, AttributeError) as exc:
        logger.warning("brand map unavailable: %s", exc)
    return _BRANDS


def brand_aliases() -> dict[str, str]:
    """商品名 → 通用名，供问句归一使用（芬必得 → 布洛芬缓释胶囊）。

    对照表里有药名即商品名的条目（云南白药膏），不做别名替换，否则「云南白药气雾剂」会被改坏。
    """
    return {item["brand"]: generic for generic, item in _brand_map().items()
            if item.get("brand") and item["brand"] != generic}


def _enrich(item: dict) -> dict:
    """补商品名与生产企业：说明书源站不提供厂家，只有确认过的品牌才补。"""
    brand = _brand_map().get(item.get("name", ""))
    if brand:
        name = brand.get("brand", "")
        # 药名本身就是商品名时不再重复括号展示（云南白药膏（云南白药膏））
        if name and name != item.get("name"):
            item.setdefault("brand", name)
        if not item.get("maker"):
            item["maker"] = brand.get("maker", "")
    return item


def label_text(row: dict) -> str:
    sec = row.get("sections") or {}
    head = "【药品说明书】%s（%s）" % (
        row.get("name", ""), row.get("dosage_form") or row.get("category") or "药品")
    parts = [
        head,
        "适应症：" + (sec.get("适应症") or sec.get("功能主治") or row.get("intro") or "")[:200],
        "用法用量：" + (sec.get("用法用量") or "")[:200],
        "禁忌：" + (sec.get("禁忌") or "")[:120],
        "注意事项：" + (sec.get("注意事项") or "")[:120],
    ]
    return "\n".join(p for p in parts if p.strip() and not p.endswith("："))


def label_texts(row: dict) -> list[str]:
    """超长说明书拆两段：适应症+用法 / 禁忌+注意事项。"""
    text = label_text(row)
    if len(text) <= LABEL_SPLIT_CHARS:
        return [text]
    sec = row.get("sections") or {}
    head = "【药品说明书】%s（%s）" % (
        row.get("name", ""), row.get("dosage_form") or row.get("category") or "药品")
    first = "\n".join(p for p in (
        head,
        "适应症：" + (sec.get("适应症") or sec.get("功能主治") or row.get("intro") or "")[:200],
        "用法用量：" + (sec.get("用法用量") or "")[:200],
    ) if p.strip() and not p.endswith("："))
    second = "\n".join(p for p in (
        head + " · 用药注意",
        "禁忌：" + (sec.get("禁忌") or "")[:120],
        "注意事项：" + (sec.get("注意事项") or "")[:120],
    ) if p.strip() and not p.endswith("："))
    return [t for t in (first, second) if len(t) >= 30]


def _load() -> None:
    global _LOADED, _RAW, _CLEAN
    with _LOCK:
        if _LOADED:
            return
        if not LABEL_PATH.exists():
            logger.warning("drug labels missing: %s", LABEL_PATH)
            _LOADED = True
            return
        raw = clean = 0
        try:
            with LABEL_PATH.open(encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    raw += 1
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    name = (row.get("name") or "").strip()
                    if not name:
                        continue
                    # 清洗口径：至少一段说明书文本达到最小长度，才进入向量库
                    if any(len(t) >= LABEL_MIN_CHARS for t in label_texts(row)):
                        clean += 1
                    if name not in _ROWS:
                        _ROWS[name] = row
                        _ORDER.append(name)
        except OSError as exc:
            logger.warning("drug labels unreadable: %s", exc)
        _RAW, _CLEAN = raw, clean
        # 加载完成后再置位，避免并发请求读到半份词表（曾经导致统计里药品数少 4 千）
        _LOADED = True
        logger.info("drug labels loaded: %s (raw=%s clean=%s)", len(_ROWS), raw, clean)


def raw_total() -> int:
    if not _LOADED:
        _load()
    return _RAW


def clean_total() -> int:
    if not _LOADED:
        _load()
    return _CLEAN


def total() -> int:
    if not _LOADED:
        _load()
    return len(_ROWS)


def _compact(row: dict) -> dict:
    sec = row.get("sections") or {}
    return _enrich({
        "name": row.get("name", ""),
        "spec": (sec.get("规格") or "").strip(),
        "usage": (sec.get("用法用量") or "").strip(),
        "indication": (sec.get("适应症") or sec.get("功能主治") or row.get("intro") or "").strip(),
        "contra": (sec.get("禁忌") or "").strip(),
        "caution": (sec.get("注意事项") or "").strip(),
        "adverse": (sec.get("不良反应") or "").strip(),
        "interaction": (sec.get("药物相互作用") or "").strip(),
        "component": (sec.get("成分") or "").strip(),
        "rx_type": row.get("rx_type", ""),
        "dosage_form": row.get("dosage_form", ""),
        "category": row.get("category", ""),
        "maker": row.get("maker", ""),
        "url": row.get("url", ""),
        "source": row.get("source", ""),
    })


def lookup(name: str) -> dict | None:
    """精确匹配 → 去剂型后缀 → 通用名做前缀（布洛芬 → 布洛芬缓释胶囊）。"""
    if not _LOADED:
        _load()
    if not name:
        return None
    row = _ROWS.get(name)
    if row:
        return _compact(row)
    for suffix in ("缓释胶囊", "缓释片", "肠溶片", "肠溶胶囊", "注射液", "口服溶液", "颗粒",
                   "胶囊", "片", "丸", "散", "糖浆", "乳膏", "滴丸", "气雾剂", "喷雾剂"):
        if name.endswith(suffix):
            base = name[: -len(suffix)]
            if base in _ROWS:
                return _compact(_ROWS[base])
    # 通用名：取以该名开头的最短剂型条目，避免「布洛芬」匹配到复方制剂
    hits = [n for n in _ORDER if n.startswith(name)]
    if hits:
        return _compact(_ROWS[min(hits, key=len)])
    return None


_SUFFIXES = ("缓释胶囊", "缓释片", "肠溶片", "肠溶胶囊", "口服溶液", "混悬液", "注射液",
             "分散片", "咀嚼片", "糖浆", "胶囊", "颗粒", "片", "散", "丸", "乳膏", "凝胶",
             "搽剂", "滴丸", "气雾剂", "喷雾剂")

_INDICATION_HITS: dict[str, list[str]] = {}


def base_name(name: str) -> str:
    for suffix in _SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    return name


# 剂型优先级：成人常用口服剂型靠前，混悬液/糖浆多为儿童剂型
_FORM_RANK = {s: i for i, s in enumerate(
    ("缓释胶囊", "缓释片", "肠溶片", "肠溶胶囊", "片", "胶囊", "颗粒",
     "口服溶液", "混悬液", "散", "丸", "糖浆", "乳膏", "凝胶"))}


def _suffix_of(name: str) -> str:
    return next((s for s in _FORM_RANK if name.endswith(s)), "")


def indicated_by(disease: str, limit: int = 3) -> list[str]:
    """说明书适应症里点名该疾病的药品，用来补图谱漏收（偏头痛漏了布洛芬）。

    按通用名去重，优先挑了有品牌可查的剂型（布洛芬缓释胶囊 = 芬必得），再按名字短的排。
    """
    if not disease:
        return []
    if disease in _INDICATION_HITS:
        return _INDICATION_HITS[disease]
    if not _LOADED:
        _load()
    brands = _brand_map()
    brand_names = {item.get("brand") for item in brands.values() if item.get("brand")}

    def rank(name: str) -> tuple:
        return (0 if brands.get(name, {}).get("brand") else 1,
                _FORM_RANK.get(_suffix_of(name), 99), len(name))

    # 同一通用名的多个剂型只留一个：先按剂型优先级挑，再整体排序（缓释胶囊 > 混悬液）
    by_base: dict[str, list[str]] = {}
    for name in _ORDER:
        row = _ROWS.get(name) or {}
        sec = row.get("sections") or {}
        indication = sec.get("适应症") or sec.get("功能主治") or row.get("intro") or ""
        if disease in indication and name not in brand_names:
            by_base.setdefault(base_name(name), []).append(name)
    picked = sorted((min(names, key=rank) for names in by_base.values()), key=rank)
    hits = picked[:limit]
    if len(_INDICATION_HITS) > 500:
        _INDICATION_HITS.clear()
    _INDICATION_HITS[disease] = hits
    return hits


def matched(names: list[str]) -> list[dict]:
    """按传入顺序返回能查到说明书的条目（查不到的直接丢弃，不占位）。"""
    return [item for _, item in match_pairs(names)]


def match_pairs(names: list[str]) -> list[tuple[str, dict]]:
    """返回 (图谱药名, 说明书条目)：名字可能不同（盐酸可乐定片 → 盐酸可乐定），

    调用方要按图谱名判断「未入库」，否则同名说明书会被算成缺失再重复展示一遍。
    """
    out: list[tuple[str, dict]] = []
    used: set[str] = set()
    for name in names:
        item = lookup(name)
        if not item or item["name"] in used:
            continue
        used.add(item["name"])
        out.append((name, item))
    return out
