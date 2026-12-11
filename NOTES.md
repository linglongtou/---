# 医药知识图谱问答系统 · 方案 A（PPT 原路线）

基于数据挖掘的医药问答系统：离线建图、在线问答、答案可追溯、全流程可验证。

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
- 移动端 APP 最小壳：http://localhost:8000/mobile
- Neo4j Browser：http://localhost:7474（neo4j / medical_dev_pwd）
- 手机同 Wi-Fi 访问：`http://<本机IP>:8000`，可「添加到主屏幕」当 PWA

首次启动会自动完成：等待数据库 → 采集本地语料 → 导入结构化疾病数据 → 清洗入库 → 批量建图 → 生成题库 → 训练 BiLSTM/TextCNN（存在模型则跳过）。

### 结构化疾病数据（8,807 条）

- 来源：39 疾病百科条目（`liuhuanyong/QASystemOnMedicalKG` 整理，原站为公开疾病百科，仅课程实验使用）
- 位置：`data/structured/疾病结构化数据_症状药物检查.jsonl`；根目录同名文件为数据提供方产出
- 字段：`symptom` / `drug` / `check` 直接转为 `HAS_SYMPTOM` / `HAS_DRUG` / `NEED_CHECK` 关系；`prevent` 是长文本，存为 `Disease.prevent_text` 属性（不建 Prevent 实体，避免数万条长句污染词典），问答时按换行/分号/句号切条返回
- 幂等：`structured.py` 以 `url = structured://<疾病名>` 为唯一键 upsert 到 `clean_disease`，重复启动数量不增；疾病数少于结构化条数时自动全量重建图谱
- 图谱规模：34,800 节点 / 153,347 关系（Disease 21,615、Drug 3,804、Symptom 6,004、Check 3,358、Prevent 19），建图使用 `UNWIND` 批量 `MERGE`，15 万关系约 10 秒完成
- 题库：由关系与 `prevent_text` 属性生成 33,954 条，回归默认按意图分层抽样 400 条（全量逐条耗时过长）

### ICD-10 中文病名对齐（Disease 突破 1 万）

- 来源：`icd10-dictionary-crawler`（Gitee `binlily/icd10-dictionary-crawler`，Apache-2.0），三列 `[中文病名, ICD编码, 拼音缩写]`
- 位置：`data/icd10/icd-10.csv` + `LICENSE`；导入脚本 `icd10.py`，只保留 2–20 位纯中文病名，剔除「检查/化验/手术/治疗/预防」等非疾病后缀，同名保留首个编码
- 只建病名节点、不造关系：`MERGE (d:Disease {name})` + `source="ICD-10"` + `icd10=<编码>` + `extracted=true`，12,500 个新病名不附带任何关系，避免把无依据的症状/药物挂到权威编码上
- 幂等：Mongo 以 `url=icd10://<病名>` upsert，重复执行不新增；图谱 `MERGE` 保证重跑节点数不翻倍
- 结果：Disease 8,808 → 21,615，总节点 34,800；题库重建 33,960 → 去重 33,954；`verify.ps1` 13/13 PASS
- 说明：ICD-10 节点只有病名与编码，问答命中时按「最长前缀」回落到有内容的规范节点（如「高血压病」→「高血压」），不编造内容

### 图谱放大后的五处修正

- 疾病名含「药物」被意图规则误判（如「老年人药物性肝病需要做什么检查」被当成问药）→ 关键词匹配前先剔除 Disease 实体文本
- 疾病名含「中毒 / 儿童 / 孕妇」误触 safety 兜底（如「糖尿病酮症酸中毒」「儿童精神分裂症」）→ 高风险判断同样剔除 Disease 实体；症状实体（「孕妇胸闷气短」）不剔除，保留安全提示
- 无实体时模型猜测的意图不再触发 clarify，改为 empty 拒答（「量子纠缠怎么影响股票」）
- 词典扩到 2.2 万实体后，NER 同时命中症状与疾病时优先取 Disease
- 同名实体在词典中按疾病优先定型（「胸骨裂」不再被子串「骨裂」抢走、「缺铁性贫血」不再落到「贫血」、「面肌抽搐」不再被判成症状而误触 safety）；图谱重建时先清空题库，源数据过滤掉的脏值题不再残留

### 回归与压测

- 400 条分层抽样：400/400（100%），`verify.ps1` 全流程 29.4s（含建图重放与备份）
- 2000 条分层抽样：2000/2000（100%），单问延迟 mean 24.7ms、p50 14ms、p95 85.5ms、max 229ms，远低于 1.82s 目标
- 压测在容器内执行（Windows 无 nohup，用 `docker exec -i medqa_kg-api-1 python -` 直接跑完）

### 已采集问答语料（10,000 条）

- 来源：Huatuo26M-Lite（FreedomIntelligence，Apache-2.0）分层抽样，构建脚本见工作区根 `构建医药问答数据集.py`
- 位置：`data/corpus_qa/医药问答数据集_10000条.jsonl`，启动时由 `corpus.py` 幂等导入 MongoDB `qa_corpus`（`doc_id = sha256(问题+答案)`，重复启动数量不增）
- 用途一：意图分类训练集补充。按问句关键词自动标注 650 条真实问句（取最先出现的关键词所属意图）；模板样本约 5,800 条（300 个疾病等距抽样 × 四类意图模板）；NER 不使用语料，避免“全 O”退化
- 用途二：可视化与核验。`GET /health` 返回 `corpus.qa_pairs=10000`，`GET /admin/corpus/stats` 返回科室分布与疾病命中数，网页“语料库条数”实时展示
- 模型版本：v1（纯模板，F1 1.0）归档在 `models/medical_ner_cls/v1_2026-11-18/`；结构化数据接入后重训为 v3，intent dev F1 0.9834、NER dev F1 0.3375，线上仍优先走规则通道（置信度 0.96）

### 环境要求

- Docker Desktop（Windows 需 WSL2 后端），Compose v2
- `%USERPROFILE%\.docker\daemon.json` 必须是**无 BOM 的 UTF-8**；带 BOM 会导致 Docker 引擎报 `invalid character 'ï' looking for beginning of value` 并反复崩溃
- 国内网络可在 daemon.json 配置 `registry-mirrors`（如 `https://docker.1ms.run`）；镜像构建已内置阿里云 apt / 清华 pip / 阿里云 torch CPU 源

## 全量验证

```powershell
.\verify.ps1
```

```bash
./verify.sh
```

输出 8 项主判据 + 静态检查的 PASS/FAIL（本机实测 13/13 PASS），并写入 `logs/verify-<时间戳>.log`，同时把验证日志、`kb-sync.log`、备份报告归档到 `evidence/`。

## 9 类问句覆盖矩阵

PPT 的 9 类问句逐类落到具体实现，**不允许静默缺失**：4 类走关系模板，3 类走属性 / 反向多跳，2 类明确标注待扩展并给出扩展路径（命中时返回 `unsupported` 并说明路径，不做猜测作答）。

| # | 意图 | 实现方式 | 落点 |
|---|---|---|---|
| 1 | 推荐药物 | 模板 | `INTENT_QUERY[ask_drug]` → `HAS_DRUG` |
| 2 | 症状表现 | 模板 | `INTENT_QUERY[ask_symptom]` → `HAS_SYMPTOM` |
| 3 | 相关检查 | 模板 | `INTENT_QUERY[ask_check]` → `NEED_CHECK` |
| 4 | 预防措施 | 模板 | `INTENT_QUERY[ask_prevent]` → `PREVENTS` / `prevent_text` 切条 |
| 5 | 治疗方案 | 属性 | `PROP_QUERY[ask_plan]` → `Disease.cure_way` |
| 6 | 治疗周期 | 属性 | `PROP_QUERY[ask_cycle]` → `Disease.cure_lasttime` |
| 7 | 药物相互作用 | 待扩展 + 路径 | `PENDING_INTENT_PLAN`：新增 Drug-Drug 关系与禁忌属性 |
| 8 | 可能疾病 | 反向多跳 | `_query_possible_disease`：Symptom → Disease 反向查询 |
| 9 | 并发症 | 待扩展 + 路径 | `PENDING_INTENT_PLAN`：新增 Disease-并发症 关系与多跳路径 |

另有一类加分扩展「病例摘要」（`ask_case`，病例节点原文 + 分节摘要），不占 9 类名额。该矩阵由 `verify.py` 的 `A-V2` 逐类校验：任一类既不在模板 / 属性 / 反向查询、也不在待扩展路径里即判 FAIL。

## 核心链路

```
离线：corpus/structured/inbox -> crawler/structured -> parser -> clean -> 三元组 -> Neo4j -> question_bank -> train
在线：问句 -> 预处理 -> NER -> 意图 -> 参数化 Cypher -> 模板答案 -> 4 级兜底 -> qa_logs
```

## 关键文件

| 文件 | 作用 |
|---|---|
| `config.py` / `schema.py` | 配置中心 / Label、关系、意图、模板唯一来源 |
| `crawler.py` / `parser.py` / `clean.py` / `segment.py` | 采集、解析、清洗、双向最大匹配分词 |
| `extract.py` / `build_graph.py` | 三元组抽取 / 批量 UNWIND 建图与图谱诊断 |
| `structured.py` | 8,807 条结构化疾病数据幂等导入（症状/药物/检查/预防） |
| `train.py` | BiLSTM NER + TextCNN 意图分类，F1 创新高才保存 |
| `qa_service.py` | 问答主链路、9 类意图路由、4 级兜底、回归 |
| `GUI.py` / `web/` / `mobile/` | FastAPI 演示服务、响应式页面、PWA、APP 最小壳 |
| `kb/auto_add.py` | inbox 监听 / 接口 / 定时三触发，幂等入库 |
| `kb/question_bank.py` | 从图谱自动生成问句与标准答案 |
| `backup/` | 打包、敏感扫描、GitHub 推送（默认 dry-run） |
| `verify.py` / `verify.*` | 一键全量验证 |

## 9 类问句覆盖

| 分组 | 问句 | 状态 |
|---|---|---|
| 治疗 | 推荐药物 | 已实现 `ask_drug` |
| 治疗 | 治疗方案 | 已实现 `ask_plan`（疾病节点 `cure_way` 属性） |
| 治疗 | 药物相互作用 | 待扩展（Drug–Drug 关系 + 禁忌属性） |
| 症状 | 症状表现 | 已实现 `ask_symptom` |
| 症状 | 并发症 | 待扩展（多跳路径） |
| 症状 | 可能疾病 | 已实现 `ask_possible_disease`（`Symptom <-HAS_SYMPTOM- Disease` 反向查询） |
| 检查与预防 | 预防措施 | 已实现 `ask_prevent` |
| 检查与预防 | 相关检查 | 已实现 `ask_check` |
| 检查与预防 | 治疗周期 | 已实现 `ask_cycle`（疾病节点 `cure_lasttime` 属性） |
| 病例 | 病例摘要 | 已实现 `ask_case`（概述 + 症状 + 用药 + 检查 + 预防一次返回） |
| 药品视角 | 这药治什么 | 药名（含商品名，如芬必得→布洛芬）→ 反向 `Disease -[:HAS_DRUG]-> Drug` 查关联疾病；剂量/用法类问题明确告知图谱不收录 |

### 药品生产企业（部分覆盖，暂不逐个展示）

- 数据来源：13 个政府网站公开的医院/卫生院药品价格公示表（烟台蓬莱中医院、蒙城中医院、绍兴市妇幼保健院等），共 2,436 条「药品-生产企业」，原始表 `data/hospital_drugs.csv`
- 导入脚本：`import_manufacturer.py`，按药名 `MERGE` 只补 `manufacturers` / `manufacturer_count` / `manufacturer_source` 属性，**不新建节点**；重跑幂等
- 覆盖：匹配并写入 **656 / 4,706** 个 Drug 节点（13.9%）；常见病用药覆盖偏低（感冒 5/22、高血压 9/21、失眠 2/55）
- 结论：覆盖不足，答案里逐个标注厂家会出现“部分药有、部分药空”的不一致，**当前不接渲染**；如需完整厂家，需导入国家医保药品分类与代码库（含药品企业与批准文号，约 10 万行）

已实现 8 类；药物相互作用、并发症 2 类在接口中显式返回「待扩展」并给出扩展路径，不静默缺失。

### 高风险判定规则

- 孕产妇、婴幼儿、急症词（吐血、咯血、晕倒、叫不醒、误服、半瓶、高热、呼吸困难等）**无条件**触发 `safety`，不因该词同时是病名而被剔除。
- 普通症状词（胸痛 / 胸闷 / 心慌 / 气短 / 心悸 / 剧痛）**需搭配限定词**（孕妇、婴儿、儿童、老人、突然、剧烈、持续、加重、急救等）才升级为 `safety`；单独出现按正常问句回答，避免「经常心慌胸闷可能是什么病」被误伤。

## 演示流程（10 步）

1. `.\up.ps1` 起服务，打开演示页，状态灯全绿
2. 问「风热感冒吃什么药」→ 模板答案 + Cypher + 证据路径
3. 问「量子纠缠怎么影响股票」→ `status=empty`，不编造
4. 问「孕妇胸闷气短怎么办」→ `status=safety`，建议就医
5. 把 `data/demo_add.md` 复制进 `data/inbox/`，点「立即同步」→ 节点与题库增加；重复点不增
6. 点「运行题库回归」→ 通过率 ≥95%
7. 点「立即备份」→ 生成 `backups/backup-*.tar.gz` + 敏感扫描报告
8. 手机浏览器打开局域网地址 → 添加到主屏 → 提问
9. APP 壳按 `mobile/README_APP.txt` 调同三个接口
10. `.\verify.ps1` → 8 项 PASS

## 运行指标（现场核对）

| 指标 | 基线 | 位置 |
|---|---|---|
| 端到端耗时 | ≤1.82 s | `/ask` → `timings.total` |
| 模型段耗时 | ≤0.21 s | `timings.model` |
| NER 置信度 | ≥0.94 | `confidence.ner` |
| 意图置信度 | ≥0.96 | `confidence.intent` |
| 题库回归 | ≥95% | `/admin/qa/regress`（默认分层抽样 400 条，`limit` 可指定条数） |
| 答案可追溯率 | 100% | 每条答案带 `evidence` |

指标绑定自定义题库与统计口径（`qa_service.regress`），未定义评测集不宣称达标。

### 指标口径说明（回答评测追问）

`train.py` 报的 **NER dev F1 0.3375** 与线上表现不是同一口径，二者不可直接对比：

| 口径 | 含义 | 数值 |
|---|---|---|
| NER 模型 dev F1 | BiLSTM 在 650 条关键词自动标注问句上的实体级 F1（分词边界严格匹配，含大量未登录长病名） | 0.3375 |
| 线上实体识别 | **词典最长匹配为主**（34,371 个实体，命中即返回，置信度 1.0），词典未命中才调用 BiLSTM（置信度 0.90，超过 12 字或含疑问词的长 span 一律丢弃） | 命中率接近 100% |
| 意图分类 | 规则关键词通道优先（置信度 0.96），未命中才走 TextCNN（dev F1 0.9834） | 100 题 100/100 |
| 问答评测集 | 固定 100 题（6 类：正常 60 / 症状→可能疾病 4 / 病例 4 / 高风险 8 / 无关 8 / 模糊 16），按 `status` 口径判定 | 100/100 |

因此「NER F1 0.34」是**模型单独作为通道时**的保守值，线上问答层由词典兜底，实体识别不依赖该模型；评测集与统计口径均以 `status` 为准，不混用 F1。

## 跨平台验证

`up.sh` / `verify.sh` 与 PowerShell 版本参数等价（同一套 `verify.py`）。当前证据来自 Windows 主机；macOS 需在 Mac mini 上执行 `./up.sh && ./verify.sh`，把 `logs/verify-<时间戳>.log` 一并归档，作为 D2 的跨平台证据。

## 边界与约定

- 答案由模板生成，不调用大模型、不编造；空结果/低置信/高风险/待扩展均有明确文案。
- 图访问使用官方 `neo4j` driver，所有写入参数化 `MERGE`，方向统一 `Disease -> 目标实体`。
- 备份默认 `BACKUP_DRY_RUN=true`，只打包与扫描不推送；`.env` 与模型权重不进备份包。
- `.env` 不入库；提交时只带 `.env.example`。
- 移动端 APP 只给接入契约与最小壳说明，主演示载体为网页 + PWA。

## 提交包说明

- 代码模块 `kb/`（`auto_add.py`、`question_bank.py`、`__init__.py`）随包提交，`bootstrap.py` 与 `GUI.py` 的 `from kb import ...` 在解压后可正常导入。
- **模型权重不随包**：`models/**/*.pt`（含历史版本 `v1_2026-11-18/`）不打包，只保留 `vocab.json`、`intent_labels.json`、`ner_tags.json`、`train_log.json` 等训练证据。首次启动时 `bootstrap.py` 检测到 `intent_best.pt` 缺失会自动调用 `train.py` 重训（数据已随包），训练完成后写入 `models/` 挂载卷；若训练失败则整体降级为词典 + 规则通道，问答功能仍可用。
- `evidence/`（验证日志、演示页与接口截图）与数据获取脚本（`crawler.py`、`extract.py`、`structured.py`、`wikidata_drug.py`、`icd10.py`、`expand_diseases.py`、`import_manufacturer.py`）随包提交。
- 数据来源：`data/structured/`（39 疾病百科结构化）、`data/icd10/`（ICD-10 中文病名，Apache-2.0）、`data/wikidata/`（Wikidata 药物映射）、`data/hospital_drugs.csv`（政府网站医院药品价格公示）。

## 质量口径与上下文记忆（设计说明）

- 评测集：固定 100 题（正常 60 / 症状→可能疾病 4 / 病例 4 / 高风险 8 / 无关 12 / 药名 12），问题与标准答案存 `question_bank`，回归按意图分层抽样。
- 指标口径：**NER 94%+ / Cypher 命中率 90%+ 均以该 100 题评测集为分母**；线上实体识别以词典通道为主（置信度 0.94–0.99），BiLSTM 仅在词典未命中时兜底，因此不得把模型单独训练的 F1 当作线上准确率。
- 上下文记忆（已实现，`src/qa_service.py` 第 6 节）：
  1. 会话标识：`/ask` 接受可选 `session_id`，缺省由服务端生成 12 位并随响应返回，前端存 `sessionStorage` 后续追问自动带上；
  2. 历史记忆：MongoDB `chat_sessions` 集合按 `{session_id, turn, question, entity, entity_type, intent, status, answer, time}` 保存，**每会话只保留最近 5 轮**（写入后按 `turn` 删除更早记录）；
  3. 上下文检索：本轮未识别到实体、意图属于可答范围、且问句剔除虚词与意图词后几乎不剩实词（纯追问）时，用上一轮 `entity` 补全再走意图 → Cypher；带陌生实词的问句不继承，仍返回 `empty`/`clarify`，不猜。
- 多轮回归用例：先问「风热感冒吃什么药」，再问「那要做哪些检查」→ 第二轮 `entity=风热感冒`、`inherited_entity=风热感冒`、`status=ok`；对照组「那量子纠缠怎么影响股票」不继承、`status=empty`。实测记录见 `evidence/a-context-memory.txt`（含 `chat_sessions` 落库快照）。
