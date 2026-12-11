"""抓取「中国医药信息查询平台」药品说明书，产出结构化药品数据。

数据源：https://www.dayi.org.cn/drug/<id>（页面为服务端渲染，正文即说明书条目）
合规：遵守 robots.txt（只抓 /drug/ 详情页，不碰 /search）；限速 + 有限并发
产物：data/drugs/drug_labels.jsonl（一行一个药品，断点续跑，已抓过的 id 跳过）
"""
import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "drugs" / "drug_labels.jsonl"
SITEMAP_INDEX = "https://www.dayi.org.cn/sitemap.xml"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

# 说明书正文小节（顺序与页面目录一致）；出现即视为新小节起点
SECTIONS = ["成分", "性状", "适应症", "功能主治", "规格", "用法用量", "不良反应", "禁忌",
            "注意事项", "药物相互作用", "药理作用", "药代动力学", "贮藏", "贮藏方法",
            "有效期", "执行标准"]
# 正文之前的属性字段（标签 → 值）
PROPS = ["英文名称", "汉语拼音", "药品分类", "药品类型", "处方类型", "医保类型", "给药途径",
         "剂型", "参考价格", "生产企业", "批准文号", "商品名"]


def fetch(url: str, retries: int = 2) -> str:
    for i in range(retries + 1):
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.status_code == 200:
                return r.text
        except requests.RequestException:
            pass
        time.sleep(1.5 * (i + 1))
    return ""


def plain_lines(html: str) -> list[str]:
    text = re.sub(r"<script[\s\S]*?</script>", " ", html)
    text = re.sub(r"<style[\s\S]*?</style>", " ", text)
    plain = re.sub(r"<[^>]+>", "\n", text)
    return [x.strip() for x in plain.splitlines() if x.strip()]


def parse(url: str, html: str) -> dict | None:
    lines = plain_lines(html)
    title = re.search(r"<title>([^<]*)</title>", html)
    name = (title.group(1).split("_")[0] if title else "").strip()
    if not name:
        return None

    # 页面先输出目录（连续列一遍小节名），再输出正文；只认「标题后紧跟正文」的那一遍
    props: dict = {}
    sections: dict = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        if line in PROPS and len(line) <= 6:
            if i + 1 < len(lines):
                props[line] = lines[i + 1]
                i += 2
                continue
        if line in SECTIONS and len(line) <= 6:
            body: list[str] = []
            j = i + 1
            while j < len(lines) and not (len(lines[j]) <= 6 and
                                          (lines[j] in SECTIONS or lines[j] in PROPS)):
                body.append(lines[j])
                j += 1
            if body and line not in sections:
                sections[line] = "\n".join(body).strip()
            i = j
            continue
        i += 1

    # 正文前有一段「XX，西药名/中成药名。……」概述，中成药页面往往没有单独的功能主治小节
    intro = ""
    first_prop = next((i for i, l in enumerate(lines) if l in ("英文名称", "汉语拼音", "药品分类")), -1)
    if first_prop > 0:
        window = lines[max(0, first_prop - 5):first_prop]
        intro = max(window, key=len) if window else ""
    if intro and "名。" not in intro and len(intro) < 20:
        intro = ""

    if not (sections.get("适应症") or sections.get("功能主治") or sections.get("用法用量")
            or sections.get("规格")):
        return None
    ident = re.search(r"/drug/(\d+)", url)
    return {
        "id": ident.group(1) if ident else url,
        "url": url,
        "name": name,
        "en_name": props.get("英文名称", ""),
        "category": props.get("药品分类", ""),
        "drug_type": props.get("药品类型", ""),
        "rx_type": props.get("处方类型", ""),
        "insurance": props.get("医保类型", ""),
        "route": props.get("给药途径", ""),
        "dosage_form": props.get("剂型", ""),
        "price": props.get("参考价格", ""),
        "maker": props.get("生产企业", ""),
        "intro": intro,
        "sections": sections,
        "source": "中国医药信息查询平台（dayi.org.cn）药品说明书",
    }


def sitemap_urls() -> list[str]:
    idx = requests.get(SITEMAP_INDEX, headers=HEADERS, timeout=30).text
    maps = [u for u in re.findall(r"<loc>([^<]+)</loc>", idx) if "-drug-" in u]
    urls: list[str] = []
    for m in maps:
        urls += re.findall(r"<loc>([^<]+)</loc>", requests.get(m, headers=HEADERS, timeout=30).text)
    return urls


def done_ids() -> set[str]:
    ids: set[str] = set()
    if not OUT.exists():
        return ids
    with OUT.open(encoding="utf-8") as f:
        for line in f:
            try:
                ids.add(json.loads(line)["id"])
            except Exception:
                continue
    return ids


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0, help="只抓前 N 个（调试用）")
    args = ap.parse_args()

    OUT.parent.mkdir(parents=True, exist_ok=True)
    urls = sitemap_urls()
    seen = done_ids()
    todo = [u for u in urls if re.search(r"/(\d+)$", u).group(1) not in seen]
    if args.limit:
        todo = todo[: args.limit]
    print(f"药品详情页 {len(urls)} 个，已抓 {len(seen)}，本轮 {len(todo)}", flush=True)
    if not todo:
        return 0

    t0 = time.time()
    written = 0
    with OUT.open("a", encoding="utf-8") as out, ThreadPoolExecutor(max_workers=args.workers) as ex:
        futures = {ex.submit(fetch, u): u for u in todo}
        for i, fut in enumerate(as_completed(futures), 1):
            url = futures[fut]
            html = fut.result()
            if html:
                row = parse(url, html)
                if row:
                    out.write(json.dumps(row, ensure_ascii=False) + "\n")
                    out.flush()
                    written += 1
            if i % 200 == 0:
                rate = i / max(time.time() - t0, 1e-6)
                print(f"[crawl] {i}/{len(todo)} ok={written} {rate:.1f}/s", flush=True)
    print(f"完成：写入 {written} 条 → {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
