#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

docker info >/dev/null 2>&1 || { echo "Docker 引擎未运行，请先启动 Docker Desktop"; exit 1; }

docker compose config -q
docker compose up -d --wait

if [ ! -f models/Qwen3-Embedding-0.6B-ONNX/onnx/model_int8.onnx ]; then
  echo "首次运行需下载本地 0.6B 向量模型（Qwen3-Embedding-0.6B int8，约 596 MB）..."
  python3 tools/download_model.py
fi

PORT="8000"
if [ -f .env ]; then
  PORT="$(grep -E '^HOST_API_PORT=' .env | cut -d= -f2 || true)"
  PORT="${PORT:-8000}"
fi

echo "等待 API 与向量模型就绪..."
for _ in $(seq 1 40); do
  sleep 3
  if curl -fsS "http://localhost:${PORT}/health" | grep -q '"ok":true,"backend"'; then
    break
  fi
done

docker compose ps --format "table {{.Name}}\t{{.Status}}"
echo
echo "演示页:      http://localhost:${PORT}"
