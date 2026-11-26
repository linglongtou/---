"""敏感信息扫描与脱敏：密钥、私钥、手机号、证件号。"""
import re

PATTERNS = {
    "api_key": re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),
    "private_key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "phone": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "id_card": re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
}


def scan_text(text: str) -> list:
    hits = []
    for name, pattern in PATTERNS.items():
        for match in pattern.finditer(text or ""):
            hits.append({"type": name, "sample": _mask(match.group(0))})
    return hits


def scan_files(files: list) -> list:
    hits = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for hit in scan_text(text):
            hits.append({**hit, "file": str(path)})
    return hits


def redact_text(text: str) -> str:
    text = PATTERNS["phone"].sub("1**********", text or "")
    text = PATTERNS["id_card"].sub("******************", text)
    text = PATTERNS["api_key"].sub("sk-***", text)
    return text


def _mask(value: str) -> str:
    if len(value) <= 6:
        return "***"
    return value[:3] + "***" + value[-2:]
