#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

if ! command -v docker >/dev/null 2>&1; then
  if [ -x "/Applications/Docker.app/Contents/Resources/bin/docker" ]; then
    export PATH="/Applications/Docker.app/Contents/Resources/bin:$PATH"
  fi
fi

echo "== S1 Compose 语法 =="
docker compose config -q && echo "[PASS] compose config" || { echo "[FAIL] compose config"; exit 1; }

echo "== 1 容器健康 =="
services="mongo neo4j api backup"
running=$(docker compose ps --services --status running || true)
ok=1
for s in $services; do
  if echo "$running" | grep -qx "$s"; then
    echo "[PASS] $s running"
  else
    echo "[FAIL] $s not running"
    ok=0
  fi
done

docker compose exec -T api python src/verify.py --containers-ok "$ok"
code=$?
exit $code
