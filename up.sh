#!/usr/bin/env bash
# 一键启动：模型 → 容器 → 空库后台建图与入库。首次启动约 3 分钟服务可用，数据在后台补齐。
set -euo pipefail
cd "$(dirname "$0")"

docker info >/dev/null 2>&1 || { echo "Docker 引擎未运行，请先启动 Docker Desktop"; exit 1; }

# 首次运行自动生成 .env，避免验收机需要手工复制这一步
if [ ! -f .env ]; then
  cp .env.example .env
  echo "未发现 .env，已从 .env.example 生成（默认值可直接运行，端口 8001）"
fi

PORT="$(grep -E '^HOST_API_PORT=' .env 2>/dev/null | cut -d= -f2 || true)"
PORT="${PORT:-8001}"

# 1) 先准备向量模型：api 启动即加载，缺失会让健康检查一直失败
#    用 curl 下载，不依赖本机 Python 与任何 pip 包
MODEL_DIR="models/Qwen3-Embedding-0.6B-ONNX"
MODEL="$MODEL_DIR/onnx/model_int8.onnx"
if [ ! -f "$MODEL" ]; then
  echo "[1/3] 下载本地 0.6B 向量模型（int8，约 585 MB，来自 ModelScope）..."
  API="https://www.modelscope.cn/api/v1/models/onnx-community/Qwen3-Embedding-0.6B-ONNX/repo?Revision=master&FilePath="
  for f in config.json tokenizer.json tokenizer_config.json special_tokens_map.json onnx/model_int8.onnx; do
    dst="$MODEL_DIR/$f"
    if [ -s "$dst" ]; then continue; fi
    mkdir -p "$(dirname "$dst")"
    echo "  下载 $f ..."
    curl -fL --retry 3 --retry-delay 3 --connect-timeout 30 \
      -o "$dst.part" "${API}${f}" || { echo "模型文件 $f 下载失败，请检查网络后重新运行（已下载的文件会自动跳过）"; exit 1; }
    mv "$dst.part" "$dst"
  done
fi

# 2) 起服务并等待健康，超时直接报错而不是无限挂起
echo "[2/3] 启动容器并等待健康..."
docker compose config -q
docker compose up -d --wait --wait-timeout 300

# 3) 空库时在容器内后台建图与入库：服务立刻可用，数据边跑边补，脚本不会卡住
echo "[3/3] 检查知识库..."
NODES="$(curl -fsS --max-time 120 "http://localhost:${PORT}/health" | sed -n 's/.*"nodes":\([0-9]*\).*/\1/p' || true)"
CHUNKS="$(curl -fsS --max-time 30 "http://localhost:${PORT}/admin/kb/stats" | sed -n 's/.*"total_chunks":\([0-9]*\).*/\1/p' || true)"

if [ "${NODES:-0}" = "0" ]; then
  echo "图谱为空，后台建图（约 1-2 分钟，期间问答自动走向量链路）..."
  docker compose exec -d api sh -c 'python -m tools.build_graph >> /app/logs/bootstrap.log 2>&1'
fi

INGESTING=0
if [ "${CHUNKS:-0}" = "0" ]; then
  echo "知识库为空，后台入库（最小集约 3,100 块，纯 CPU 约 5-10 分钟）..."
  echo "期间页面可以直接提问，向量点数会持续增长。"
  docker compose exec -d -e EMBED_BATCH=16 -e EMBED_WORKERS=1 api sh -c 'python -m tools.bootstrap_ingest >> /app/logs/bootstrap.log 2>&1'
  INGESTING=1
  for _ in $(seq 1 12); do
    sleep 10
    CHUNKS="$(curl -fsS --max-time 30 "http://localhost:${PORT}/admin/kb/stats" | sed -n 's/.*"total_chunks":\([0-9]*\).*/\1/p' || true)"
    echo "  入库进度: ${CHUNKS:-0} 点"
    if [ "${CHUNKS:-0}" -ge 3100 ]; then INGESTING=0; break; fi
  done
fi

docker compose ps --format "table {{.Name}}\t{{.Status}}"
echo
echo "向量点: ${CHUNKS:-0}"
echo "演示页: http://localhost:${PORT}"
echo "移动壳: http://localhost:${PORT}/app"
if [ "$INGESTING" = "1" ]; then
  echo
  echo "知识库仍在后台入库，可继续提问，进度看 http://localhost:${PORT}/health 的 qdrant.points；"
  echo "或执行 docker compose logs -f api 查看入库日志。"
fi
if [ -f logs/bootstrap.log ] && grep -q Traceback logs/bootstrap.log; then
  echo
  echo "后台建图/入库出现异常，详见 logs/bootstrap.log"
fi
