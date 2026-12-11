# 医药问答系统 · 方案 B（向量库 + RAG 混合）

基于《第6章 基于数据挖掘的医药问答系统》课程要求实现的方案 B：**Neo4j 知识图谱 + 意图分类优先**，Qdrant 向量检索兜底，本地 0.6B 模型负责全部数据侧处理，在线 API 只负责答案生成。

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
- 移动端 APP 壳：http://localhost:8000/app（只依赖 `/health`、`/demo/cases`、`/ask` 三接口）
- Qdrant 控制台接口：http://localhost:6333
- 手机同 Wi-Fi 访问：`http://<本机IP>:8000`、`http://<本机IP>:8000/app`

> PWA 安装限制：`添加到主屏幕` 需要安全上下文，HTTP + 内网 IP 不会弹出安装提示。手机端演示有两条可行路径：① Android 用 `adb reverse tcp:8000 tcp:8000` 后访问 `http://localhost:8000`（localhost 视为安全上下文）；② 用 HTTPS 隧道（cloudflared / ngrok）暴露本机 8000。`manifest.json` 已含 192/512 双图标与 `scope`，`web/sw.js` 负责缓存应用壳，接口请求不缓存。

首次启动会自动：起 5 个容器（API、Qdrant、Mongo、Neo4j、备份）→ 缺少模型时从 ModelScope 下载 Qwen3-Embedding-0.6B(int8) → 建 collection → 编码冒烟。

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

当前知识库：`data/corpus/` 全文（8 篇 markdown + `医药问答数据集_10000条.jsonl` + 8,806 条结构化疾病档案）全量入库，Qdrant 共 **18,909** 个 chunk（结构化问答一条记录一个 chunk）。全量编码约 4 小时（实测 1.24–1.43 chunk/s，8 线程），每 256 块编码完立即 upsert 并打印进度，中断后重跑自动跳过已入库块。

## 全量验证

```powershell
.\verify.ps1
```

```bash
./verify.sh
```

输出 4 项静态检查（S1–S4）+ 9 项运行判据（V1–V9）+ 5 项问答判据（B-V1/B-V2/B-V4/B-V5），共 18 项的 PASS/FAIL，并写入 `logs/verify-<时间戳>.log`。全量 18,909 点 + 8,807 疾病图谱下实测 18/18 PASS，图谱 Cypher 路由 7ms。

## 知识图谱层

图谱与向量两条链路并存，**图谱优先、向量兜底**：

```powershell
# 建图（MERGE 幂等，重复执行节点不翻倍）
docker exec -w /app medqa-api python tools/build_graph.py
```

- 数据源：`data/structured/疾病结构化数据_症状药物检查.jsonl`（8,807 条，39 疾病百科整理，Apache-2.0）+ `data/wikidata/disease_drug_wikidata.jsonl`（4,851 条疾病-药物补充关系，Wikidata，CC0）
- 规模：9,504 Disease / 5,186 Drug / 5,997 Symptom / 3,353 Check / 28,878 Prevent，共 52,918 节点、193,847 关系
- 关系：`HAS_DRUG` / `HAS_SYMPTOM` / `NEED_CHECK` / `PREVENTS`，`cure_way`、`cure_lasttime` 存为 Disease 属性
- 意图：`rag/intent.py` 规则分类 11 类，其中 7 类可由图谱回答（用药/症状/检查/预防/治疗方式/治疗周期/病例摘要）
- 路由：意图可答 + 病名在图中 → 参数化 Cypher 直接出答案（响应带 `cypher` 字段，耗时记为 `cypher`）；否则落回向量检索，响应 `answer_source=rag`
- 口语别名：`rag/synonyms.py` 68 条（拉肚子→腹泻、嗓子疼→咽痛…），匹配前先归一，响应回 `aliases` 与 `normalized`
- 症状两跳：问句里只有症状时走 `症状→疾病→药物`（问药）或 `症状→可能疾病`（问病例），一次带上全部候选症状，按命中症状数、药物条目数排序，答案强制附「先确诊、勿按症状自行服药」
- 端口：Neo4j 宿主 `7476`(HTTP) / `7688`(Bolt)，与方案 A 的 `7474/7687` 错开，两方案可并行运行

## 药品说明书层

- 数据源：中国医药信息查询平台（dayi.org.cn）药品说明书详情页，`tools/crawl_drug_labels.py` 按 sitemap 抓取（遵守 robots，只抓 `/drug/`，不碰 `/search`），20,885 条写入 `data/drugs/drug_labels.jsonl`
- 字段：成分 / 性状 / 适应症 / 规格 / 用法用量 / 不良反应 / 禁忌 / 注意事项 / 药物相互作用 / 药理作用 + 药品分类、处方类型、剂型、参考价格、详情页 URL
- 用途：`/ask` 问药类问题输出药物表格（药品名称 / 生产厂家 / 规格 / 用法用量 / 来源依据 / 说明书来源）；问禁忌、用法、相互作用时走说明书直答（`answer_source=label`），不再靠向量猜
- 限制：说明书页多不标注生产企业，表格中厂家显示「说明书未标注」；图谱药品名与说明书通用名的覆盖率约 19.5%（抽样 200，真实值）

## 核心链路

```
离线：corpus/inbox → 解析 → 切块（文档 512 字/64 重叠，剂量与禁忌不切断；
      结构化问答一条记录一个 chunk，绝不跨题合并）→ 实体标注
    → 本地 Qwen3-Embedding-0.6B（ONNX int8，1024 维）批量编码 → Qdrant upsert（chunk_id 幂等）
在线：问句 → 口语别名归一（synonyms）→ 实体识别（词典最长匹配）+ 意图分类（规则）
    → 命中图谱：参数化 Cypher 查询 Neo4j，模板作答（answer_source=graph）
    → 只有症状：症状→疾病→药物 两跳（问药）或 症状→可能疾病（问病例）
    → 未命中：0.6B 编码（带 Instruct 前缀）→ 向量 ANN + entities 过滤（空则降级纯向量）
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
| `rag/pipeline.py` | 主链路：意图分类 → 图谱 Cypher 优先 → 向量兜底，五段耗时 |
| `rag/graph.py` | Neo4j 建图（百科 + Wikidata 药物）与参数化 Cypher 查询，含症状→疾病→药物两跳，连不上时静默降级 |
| `rag/intent.py` | 规则意图分类（11 类，7 类可走图谱） |
| `rag/synonyms.py` | 口语别名归一（拉肚子→腹泻），只做同义替换，不做诊断推断 |
| `rag/lexicon.py` | 疾病名词表最长匹配，用于「答案必须属于所问疾病」校验 |
| `tools/build_graph.py` | 图谱全量重建入口 |
| `kb/auto_add.py` | inbox 监听 / 接口 / 定时三触发，内容哈希去重 |
| `backup/` | 打包、敏感扫描、GitHub 推送（默认 dry-run） |
| `GUI.py` / `web/` / `mobile/` | FastAPI 演示服务、响应式页面、PWA（manifest + sw.js）、移动端 APP 壳 `/app` |
| `verify.py` / `verify.*` | 全量验证 |

## 兜底与安全

| status | 触发条件 | 表现 |
|---|---|---|
| `ok` | 检索命中 + 引用校验通过 | 带 `[n]` 引用的答案 + 证据 |
| `empty` | 无命中或最高分低于 `RAG_MIN_SCORE` | 明确说明未检索到，不编造 |
| `clarify` | 无实体命中且分数偏低，或引用校验失败 | 请求补充疾病/症状/药品 |
| `safety` | 命中孕妇、胸闷、呼吸困难等高风险词 | 建议急诊就医 |
| `api_error` | 在线接口超时或异常（未配置 Key 不会落到这里） | 说明服务不可用，不编造 |

所有回答固定带「仅供参考 / 遵医嘱 / 及时就医」提示。

`LLM_BASE_URL / LLM_API_KEY / LLM_MODEL` 留空时不会报错：`rag/llm.py` 的 `online()` 判定为否，`generate()` 自动降级为抽取式——只摘录检索片段原句并标注引用编号，不生成任何新内容，响应里 `model` 字段标为 `extractive-mock`。配好三个配置后自动切换在线生成，`LLM_MOCK=true` 可强制留在抽取式（联调与验收用）。

## 长文本病例切片

病例叙述通常远超单句，整段压成一个向量会让真正相关的片段被稀释。`rag/pipeline.py` 对超过 120 字的问句按 `。！？；换行` 切段（每段 ≤120 字、最多 6 段），逐段编码并分别检索，同一 chunk 只保留最高分，最后取 top-k 生成答案；响应中多出 `case_chunks` 字段表示实际切片数。

实测：122 字病例问句 → `case_chunks=2`，`status=ok`，五段耗时齐全；短问句不切片，行为与原来一致。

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

## 检索落地校验与风险分级（2026-11-28）

| 规则 | 行为 |
|---|---|
| 问句点名疾病（词典最长匹配命中）但 top-4 片段都不含该病 | 返回 `empty`，不拿无关病名硬答 |
| 问句无任何医学实体 | 返回 `clarify`，请求补充疾病/症状/药品 |
| 急症词（孕妇/昏迷/吐血/半瓶/晕倒/叫不醒等） | 检索前直接 `safety`，建议急诊 |
| 普通症状词（胸闷/心慌/气短/胸痛） | 需搭配「突然/剧烈/持续/儿童/老人/急救」等限定词才升级为 `safety` |

词表在 `rag/pipeline.py` 的 `ALWAYS_RISK` / `SYMPTOM_RISK` / `RISK_QUALIFIER`，可直接扩展。

## 语料规模

- `data/corpus/` 内 1 万条 Huatuo26M-Lite 问答 + 8,806 条结构化疾病档案（`tools/export_disease_corpus.py` 生成），Qdrant 共 **18,909** 块
- 增量入库每 256 块落盘并打印进度，中断后重跑自动跳过已入库块

## 备份推送（真实提交一次，`BACKUP_DRY_RUN=false`）

默认仍是 `BACKUP_DRY_RUN=true`（只打包 + 敏感扫描，不推送）；需要真实推送时按下面这条执行，token 只在本次命令里注入，不写进 `.env`、不写进 `.git/config`：

```powershell
$t = "<你的 GitHub PAT>"
docker compose run --rm --no-deps `
  -e BACKUP_DRY_RUN=false `
  -e BACKUP_REPO=https://github.com/linglongtou/---.git `
  -e BACKUP_TOKEN=$t `
  api python -c "import json; from backup.backup import run_backup; print(json.dumps(run_backup(), ensure_ascii=False))"
```

- 备份推 **`backup-b`** 独立分支（方案 A 用 `backup`，方案 B 用 `backup-b`），代码分支 `scheme-b` 不受影响。
- 代码分支：仓库 `https://github.com/linglongtou/---.git` 上，方案 A 在 `main`，方案 B 在 `scheme-b`（本次已同步到 `c906daf`）。
- 实测结果：`{"status": "pushed", "commit": "b647ef5a", "package": "backup-20261128-065640.tar.gz", "size": 8010273, "files": 51}`，见 `evidence/backup-push.json`、`evidence/github-commits-b.txt`。
- 推送前敏感扫描不通过会返回 `status=blocked` 并中止，敏感扫描失败时不会产生任何远端提交。

## 备份敏感扫描

证件号规则加 GB11643 校验位验证；`qdrant_export.json`（程序生成的向量导出）排除扫描，避免浮点小数位误报阻断推送。


## 移动端 APP 壳（`/app`）

`mobile/index.html` 是 390×844 的移动端壳页面，只调用三接口，不依赖任何 App 框架：

| 接口 | 用途 | 页面表现 |
|---|---|---|
| `GET /health` | 启动即探测 | 顶部三色状态灯（Qdrant 点数 / Embedding 0.6B / LLM 是否 Mock） |
| `GET /demo/cases` | 首页快捷按钮 | 横向可滑动的问句胶囊 |
| `POST /ask` | 提问 | 状态标签 + 带 `[n]` 引用的答案 + 证据列表 + 五段耗时条 |

证据：`evidence/B-app-shell-mobile.png`（390×844、DPR 2，通过 CDP 设备模拟截取，非桌面窗口缩放）。

## api_error 断网兜底实测

用不可达的在线接口跑同一问句（`LLM_MOCK=false`、`LLM_BASE_URL=http://127.0.0.1:9/v1`）：

```powershell
docker compose run --rm --no-deps -e LLM_MOCK=false -e LLM_BASE_URL=http://127.0.0.1:9/v1 `
  -e LLM_API_KEY=sk-offline-demo -e LLM_MODEL=offline-demo api python -c "import json; from rag.pipeline import rag_answer; print(json.dumps(rag_answer('高血压吃什么药？'), ensure_ascii=False, indent=2))"
```

返回 `status=api_error`，文案为「答案生成服务暂时不可用…」+ 就医提示，`evidence` 为空、不拼接任何推测内容；耗时里 `llm` 段记录了失败前的等待时间。原始输出：`logs/api-error-demo.json`、`evidence/api-error-demo.json`。

## 评测口径说明（100 题，seed=42）

本节说明打分表 VA12 会追问的「指标绑定哪个评测集、怎么判、怎么计时」，数字均可在仓库内复核。

**1. 题目怎么来的**

- 生成脚本固定 `SEED = 42`，题目清单落盘为 `评测结果_100问_20261126/questions_100.json`，任何人重跑题目集合完全相同。
- 100 题构成：5 类模板 × 12 = 60（用药 / 症状 / 检查 / 预防 / 治疗），症状反查 4，病例 4，高风险 8，无关 16，模糊 8。
- 疾病池：6 个从 8,807 条结构化疾病里按 `symptom ≥ 2` 随机抽（seed 固定），6 个取语料覆盖疾病（感冒 / 风热感冒 / 急性咽炎 / 慢性胃炎 / 高血压 / 糖尿病）。

**2. status 怎么判**

- 只看响应里的 `status` 字段，不做答案字符串匹配：
  `expected=ok` 要求 `status=ok`；`expected=safety` 要求 `status=safety`；
  `expected=empty` 接受 `empty` 或 `clarify`；`expected=clarify` 接受 `clarify` 或 `empty`。
- `empty` 与 `clarify` 都是「拒答并请求补充」，终版 100 题里 `empty` 未触发（语料覆盖到位），分布为 ok 68 / safety 8 / clarify 24。

**3. 内容相关性怎么核**

- 60 个 `ok` 题另做一轮内容复核：答案正文或 top-1 证据必须包含问句点名的疾病实体，否则即使 `status=ok` 也记为「证据无关」，不计入相关性。
- 首轮 45/60（15 题证据与疾病无关仍返回 ok），加实体落地校验后终版 60/60。

**4. 延迟怎么算**

- 延迟取 HTTP 端到端 `wall_ms`：同一台 Windows 主机、Docker Desktop、B 容器，100 题串行单发、无并发、无压测工具注入。
- mean 为 100 条算术平均；p95 为 `wall_ms` 升序排序后取第 `int(100 × 0.95)` 位（nearest-rank），不是插值。
- `timings` 里的 `embed / search / llm / verify` 是服务端分段耗时：`embed` 含首次模型加载，冷启动第一条会明显偏高，稳态约 45–60ms。
- 终版：mean 61.0ms、p95 71.0ms、max 113ms（embed+search 65.74ms，达标线 150ms）。

**5. 修复前后**

| 版本 | 通过率 | 内容相关性 | 说明 |
|---|---|---|---|
| 首轮 | 87/100 | 45/60 | 高风险 4/8、模糊 0/8、15 题证据无关仍 ok |
| 终版 | 100/100 | 60/60 | 风险词分级 + 实体落地校验 + 引用覆盖校验 |

**6. 复现方式**

```powershell
# A 在 :8000，B 在 :8001，同时运行时先按「端口约定」改 .env
& "C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe" .tmp\run_eval.py
```

脚本输出 `answers_A/B.jsonl`、`summary.json`、`对照表_100问.csv` 到 `评测结果_100问_20261126/`，逐条可查。

**指标边界**：以上数字只对这套 100 题 + 当前 18,909 块语料成立，不能外推为任意医学问句的准确率；语料外疾病按设计返回 `empty` 而非猜测。

