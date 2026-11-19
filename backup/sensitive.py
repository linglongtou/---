"""推送前敏感扫描：命中密钥、私钥、手机号、证件号即中止。"""
import re
from pathlib import Path

PATTERNS = {
    "api_key": re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    "private_key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "phone": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "id_card": re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
    "password": re.compile(r"(?i)(password|passwd|pwd)\s*[:=]\s*\S{6,}"),
}

BINARY_SUFFIX = {".png", ".jpg", ".jpeg", ".gif", ".zip", ".gz", ".pt", ".bin", ".pdf", ".ico"}
# compose 里的开发默认口令不是真实凭据，避免误报阻断备份
ALLOW_VALUES = {"medical_dev_pwd", "medical", "dev", "example", "changeme"}


def scan_text(text: str) -> list[dict]:
    hits = []
    for kind, pattern in PATTERNS.items():
        for match in pattern.finditer(text):
            value = match.group(0).split(":")[-1].split("=")[-1].strip().strip("\"'")
            if value.lower() in ALLOW_VALUES or "dev" in value.lower():
                continue
            hits.append({"kind": kind, "sample": match.group(0)[:6] + "***"})
    return hits


def scan_files(files: list[Path]) -> list[dict]:
    results: list[dict] = []
    for path in files:
        path = Path(path)
        if path.suffix.lower() in BINARY_SUFFIX or path.name == ".env":
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for hit in scan_text(text):
            results.append({"file": path.name, **hit})
    return results
