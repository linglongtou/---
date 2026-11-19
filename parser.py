"""网页解析：从疾病百科页面 HTML 中抽取六字段。"""
import json

from bs4 import BeautifulSoup

from clean import clean_text, normalize_list


def _texts(soup, selector: str) -> list:
    return [clean_text(x.get_text(" ")) for x in soup.select(selector) if clean_text(x.get_text(" "))]


def parse_disease_page(html: str, url: str = "", source: str = "") -> dict:
    """输入单个疾病页面 HTML，输出标准 record（name/desc/symptom/drug/check/prevent）。"""
    if html and html.lstrip().startswith("{"):
        try:
            data = json.loads(html)
            if isinstance(data, dict):
                record = dict(data)
                record.setdefault("url", url)
                record.setdefault("source", source)
                for field in ("symptom", "drug", "check", "prevent"):
                    record[field] = normalize_list(record.get(field))
                record["name"] = clean_text(record.get("name"))
                record["desc"] = clean_text(record.get("desc"))
                return record
        except json.JSONDecodeError:
            pass

    soup = BeautifulSoup(html or "", "html.parser")

    name = clean_text(soup.select_one("h1").get_text(" ")) if soup.select_one("h1") else ""
    if not name:
        title = soup.select_one("title")
        name = clean_text(title.get_text(" ")) if title else ""

    record = {
        "name": name,
        "desc": clean_text(soup.select_one(".desc").get_text(" ")) if soup.select_one(".desc") else "",
        "symptom": _texts(soup, ".symptom li"),
        "drug": _texts(soup, ".drug li"),
        "check": _texts(soup, ".check li"),
        "prevent": _texts(soup, ".prevent li"),
        "url": url,
        "source": source or "疾病百科",
    }

    # 兼容无 li 的段落写法
    for field, selector in (("symptom", ".symptom"), ("drug", ".drug"), ("check", ".check"), ("prevent", ".prevent")):
        if not record[field]:
            node = soup.select_one(selector)
            if node:
                record[field] = normalize_list(node.get_text(" "))

    return record
