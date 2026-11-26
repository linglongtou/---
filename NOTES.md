# 医药问答系统 · 方案 B（向量库 + RAG 混合）

基于《第6章 基于数据挖掘的医药问答系统》课程要求实现的方案 B：本地 0.6B 向量模型负责全部数据侧处理，Qdrant 做向量检索与实体过滤，在线 API 只负责答案生成。

## 一键启动

Windows：

```powershell
.\up.ps1
```

macOS / Linux：

```bash
./up.sh
```

启动后：

- 演示页：http://localhost:8000
- Qdrant 控制台接口：http://localhost:6333
- 手机同 Wi-Fi 访问：`http://<本机IP>:8000`，可「添加到主屏幕」当 PWA

首次启动会自动：起 4 个容器 → 缺少模型时从 ModelScope 下载 Qwen3-Embedding-0.6B(int8) → 建 collection → 编码冒烟。

> 说明：本机镜像站无法完整拉取 `ollama/ollama`（大层反复停滞），因此向量模型改为**进程内 ONNX Runtime 推理**，模型仍是同一个 Qwen3-Embedding-0.6B（1024 维，int8 量化，约 596 MB），单条问句编码约 45–60 ms。`ollama` 服务保留为可选 profile：`docker compose --profile ollama up -d`，并把 `EMBED_BACKEND` 设为 `ollama` 即可切回。

## 首次入库与问答

```powershell
docker exec medqa-api python -m rag.ingest
```

全量重建（清空集合后重新入库，结果写入 `logs/ingest-result.json`）：

```powershell
docker compose run -d --name medqa-ingest-full api python -u tools/batch_ingest.py
```

或在演示页点「立即同步」/ 调 `POST /admin/kb/sync`。

当前知识库：`data/corpus/` 全文（8 篇 markdown + `医药问答数据集_10000条.jsonl`）全量入库，Qdrant 共 **10,103** 个 chunk（结构化问答一条记录一个 chunk）。全量编码约 1 小时（实测 350ms/chunk，8 线程），期间点数长时间停在旧值属正常，编码完成后一次性分批 upsert。

## 全量验证

```powershell
.\verify.ps1
```

```bash
./verify.sh
```

输出 4 项静态检查（S1–S4）+ 8 项运行判据（V1–V8）+ 3 项问答性能判据（B-V1/B-V2/B-V4），共 15 项的 PASS/FAIL，并写入 `logs/verify-<时间戳>.log`。全量 10,103 点下实测 15/15 PASS，embed+search 65ms。

## 核心链路

```
离线：corpus/inbox → 解析 → 切块（文档 512 字/64 重叠，剂量与禁忌不切断；
      结构化问答一条记录一个 chunk，绝不跨题合并）→ 实体标注
    → 本地 Qwen3-Embedding-0.6B（ONNX int8，1024 维）批量编码 → Qdrant upsert（chunk_id 幂等）
在线：问句 → 0.6B 编码（带 Instruct 前缀）→ 向量 ANN + entities 过滤（空则降级纯向量）
    → top-k 证据 → 在线 API 生成 → 引用覆盖校验 → 4 级兜底 → qa_logs
      长病例（>120 字）按句切片分别编码检索，命中按最高分合并，返回 case_chunks 段数
常驻：watchdog 监听 inbox + APScheduler 定时同步 + 每日备份（默认 dry-run）
```

## 关键文件

| 文件 | 作用 |
|---|---|
| `config.py` | 配置中心，所有连接串与阈值唯一来源 |
| `rag/embed.py` | 0.6B 编码：默认进程内 ONNX（int8），文档不加前缀、查询加 `Instruct:` |
| `tools/download_model.py` | 从 ModelScope 下载 Qwen3-Embedding-0.6B(int8) 到 `models/` |
| `rag/store.py` | Qdrant 建库/写入/混合检索/降级，Mongo 日志 |
| `rag/ingest.py` | 解析、切块、实体标注、批量编码、重索引 |
| `rag/llm.py` | 在线生成、脱敏、强制引用；`LLM_MOCK=true` 时走抽取式摘要 |
| `tools/batch_ingest.py` | 全量重建入库，统计写 `logs/ingest-result.json` |
| `rag/pipeline.py` | 主链路、五段耗时、4 级兜底 |
| `kb/auto_add.py` | inbox 监听 / 接口 / 定时三触发，内容哈希去重 |
| `backup/` | 打包、敏感扫描、GitHub 推送（默认 dry-run） |
| `GUI.py` / `web/` / `mobile/` | FastAPI 演示服务、响应式页面、PWA、APP 契约 |
| `verify.py` / `verify.*` | 全量验证 |

## 兜底与安全

| status | 触发条件 | 表现 |
|---|---|---|
| `ok` | 检索命中 + 引用校验通过 | 带 `[n]` 引用的答案 + 证据 |
| `empty` | 无命中或最高分低于 `RAG_MIN_SCORE` | 明确说明未检索到，不编造 |
| `clarify` | 无实体命中且分数偏低，或引用校验失败 | 请求补充疾病/症状/药品 |
| `safety` | 命中孕妇、胸闷、呼吸困难等高风险词 | 建议急诊就医 |
| `api_error` | 在线 API 未配置 / 超时 / 异常 | 说明服务不可用，不编造 |

所有回答固定带「仅供参考 / 遵医嘱 / 及时就医」提示。

`LLM_MOCK=true`（当前 `.env` 默认）时不调用外部模型，直接摘录检索片段原句并标注引用编号作答——抽取式，不生成任何新内容，用于没有 Key 时的联调与验收；配好真实 Key 后设为 `false` 即切回在线生成。

## 长文本病例切片

病例叙述通常远超单句，整段压成一个向量会让真正相关的片段被稀释。`rag/pipeline.py` 对超过 120 字的问句按 `。！？；换行` 切段（每段 ≤120 字、最多 6 段），逐段编码并分别检索，同一 chunk 只保留最高分，最后取 top-k 生成答案；响应中多出 `case_chunks` 字段表示实际切片数。

实测：122 字病例问句 → `case_chunks=2`，`status=ok`，五段耗时齐全；短问句不切片，行为与原来一致。

## 与方案 A 并行运行的端口约定

两套方案默认都用 8000 / 27017。若同时运行，改 `.env`：

```dotenv
HOST_API_PORT=8001
HOST_MONGO_PORT=27018
```

改完 `docker compose up -d` 生效；容器内部地址不变，仍按服务名互访。

## 数据接入

- 批量语料：放进 `data/corpus/`（md / txt / html / pdf / csv / jsonl），执行 `docker exec medqa-api python -m rag.ingest` 或 `tools/batch_ingest.py`。
- 结构化问答（csv/jsonl）字段：`question` + `answer` 必填，`department` / `related_diseases` 用作来源标签；一条记录一个 chunk。
- 增量语料：放进 `data/inbox/`，watchdog 自动入库；重复投放不会重复计数。
- 实体词典：`resource/dict/entity_dict.json`，按 `疾病 / 药品 / 症状 / 检查 / 预防` 分组，最长优先匹配。
- 换 embedding 模型：改 `EMBED_MODEL` 后调 `POST /admin/kb/reindex` 全量重建。

## 边界与约定

- 本地只加载 0.6B 向量模型，不加载任何生成模型；答案生成走在线兼容接口。
- 答案只依据检索片段，引用编号必须来自给定片段；API 故障时兜底不编造。
- `.env` 不入库、不进备份包；推送前强制敏感扫描，命中即中止。
- `BACKUP_DRY_RUN=true` 为默认，只打包与扫描，不推送。
