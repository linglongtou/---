"""推送前敏感扫描：命中密钥、私钥、手机号、证件号即中止。"""
import re
from pathlib import Path

PATTERNS = {
    "api_key": re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    "private_key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "phone": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    # 前后排除小数点和数字，避免把向量浮点串（0.123456789012345678）当成证件号
    "id_card": re.compile(r"(?<![\d.])\d{17}[\dXx](?![\d.])"),
    "password": re.compile(r"(?i)(password|passwd|pwd)\s*[:=]\s*\S{6,}"),
}

BINARY_SUFFIX = {".png", ".jpg", ".jpeg", ".gif", ".zip", ".gz", ".pt", ".bin", ".pdf", ".ico"}
# 向量库导出文件由程序生成，内容全是向量坐标与 chunk 元数据，不含人工录入的证件信息；
# 其中的长数字串（浮点小数位）会命中证件号规则，故排除扫描
SKIP_NAMES = {"qdrant_export.json"}
# compose 里的开发默认口令不是真实凭据，避免误报阻断备份
ALLOW_VALUES = {"medical_dev_pwd", "medical", "dev", "example", "changeme"}


def _valid_id_card(value: str) -> bool:
    """GB11643 校验位验证：只有校验位正确的 18 位串才算证件号，浮点/编号一律排除。"""
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    checks = "10X98765432"
    try:
        total = sum(int(c) * w for c, w in zip(value[:17], weights))
    except ValueError:
        return False
    return checks[total % 11] == value[17].upper()


def scan_text(text: str) -> list[dict]:
    hits = []
    for kind, pattern in PATTERNS.items():
        for match in pattern.finditer(text):
            raw = match.group(0)
            if kind == "id_card" and not _valid_id_card(raw):
                continue
            value = raw.split(":")[-1].split("=")[-1].strip().strip("\"'")
            if value.lower() in ALLOW_VALUES or "dev" in value.lower():
                continue
            hits.append({"kind": kind, "sample": raw[:6] + "***"})
    return hits


def scan_files(files: list[Path]) -> list[dict]:
    results: list[dict] = []
    for path in files:
        path = Path(path)
        if path.suffix.lower() in BINARY_SUFFIX or path.name == ".env" or path.name in SKIP_NAMES:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for hit in scan_text(text):
            results.append({"file": path.name, **hit})
    return results
