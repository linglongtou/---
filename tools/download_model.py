"""下载本地 0.6B 向量模型 Qwen3-Embedding-0.6B（ONNX int8）到 models/ 目录。

模型来自 ModelScope（国内可直连，速度较快）。首次运行 up.ps1 / up.sh 会自动调用。
"""
import sys
import time
from pathlib import Path

import requests

OWNER = "onnx-community"
NAME = "Qwen3-Embedding-0.6B-ONNX"
TARGET = Path(__file__).resolve().parent.parent / "models" / "Qwen3-Embedding-0.6B-ONNX"
FILES = ["config.json", "tokenizer.json", "tokenizer_config.json",
         "special_tokens_map.json", "onnx/model_int8.onnx"]

API = f"https://www.modelscope.cn/api/v1/models/{OWNER}/{NAME}/repo"

TARGET.mkdir(parents=True, exist_ok=True)

for name in FILES:
    dst = TARGET / name
    dst.parent.mkdir(parents=True, exist_ok=True)
    url = f"{API}?Revision=master&FilePath={name}"
    with requests.get(url, stream=True, timeout=60, allow_redirects=True) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("Content-Length", 0))
        if dst.exists() and total and dst.stat().st_size == total:
            print(f"skip {name} ({total / 1048576:.1f} MB 已存在)")
            continue
        t0 = time.time()
        done = 0
        with open(dst, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                if not chunk:
                    continue
                f.write(chunk)
                done += len(chunk)
                if total and done % (64 << 20) < (1 << 20):
                    speed = done / 1048576 / max(time.time() - t0, 1e-6)
                    print(f"  {name} {done / 1048576:.0f}/{total / 1048576:.0f} MB {speed:.1f} MB/s",
                          flush=True)
        print(f"done {name} {dst.stat().st_size / 1048576:.1f} MB in {time.time() - t0:.0f}s",
              flush=True)

print("模型就绪:", TARGET)
sys.exit(0)
