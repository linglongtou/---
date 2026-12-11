"""首启后台入库：等价于 POST /admin/kb/sync。

up.ps1 / up.sh 在空库时以脱离终端的方式调用（docker compose exec -d），
这样服务先可用、数据边跑边补，首次启动不会因为入库耗时而卡住。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kb.auto_add import sync_once  # noqa: E402

if __name__ == "__main__":
    stats = sync_once()
    print(f"入库完成: total_chunks={stats.get('total_chunks')} "
          f"added={stats.get('added')} elapsed_ms={stats.get('elapsed_ms')}", flush=True)
