# 基于数据挖掘的医药问答系统（实验六）

依据《第6章 基于数据挖掘的医药问答系统》实现的两套医药问答系统，同一仓库按分支维护、互不依赖。

| 分支 | 方案 | 技术栈 | 验证 |
| --- | --- | --- | --- |
| `main` | **A · 知识图谱问答** | Neo4j + MongoDB + 词典/BiLSTM 实体识别 + TextCNN 意图 | `verify.ps1` 21 项全 PASS |
| `scheme-b` | **B · 图谱 + 向量混合 RAG** | Qdrant + Qwen3-Embedding-0.6B(ONNX) + Neo4j + 兼容 OpenAI 的生成接口 | `verify.py` 23 项全 PASS |

## 快速开始

```bash
# 方案 A
git clone -b main https://github.com/linglongtou/---.git medqa-kg
cd medqa-kg && cp .env.example .env
./up.sh            # Windows 用 .\up.ps1
# 演示页 http://localhost:8000    手机端 http://localhost:8000/mobile

# 方案 B
git clone -b scheme-b https://github.com/linglongtou/---.git medqa-rag
cd medqa-rag && cp .env.example .env
./up.sh            # Windows 用 .\up.ps1
# 演示页 http://localhost:8001    手机端 http://localhost:8001/app
```

两套端口分配互不冲突（A：8000/27017/7474；B：8001/27018/7476），但 16 GB 内存机器请勿同时启动，实测会 OOM（容器 exit 137）。

## 方案 A：知识图谱问答

- 图谱 39,368 节点 / 170,521 关系（Disease / Drug / Symptom / Check / Prevent），题库 33,954 条。
- 流程：预处理 → 词典最长匹配 + BiLSTM 实体识别 → 规则 + TextCNN 意图分类 → 参数化 Cypher → 模板作答；四级兜底 ok / empty / safety / clarify。
- 首次启动 `src/bootstrap.py` 自动建库、导数据、建图、生成题库并训练模型，全程幂等。
- 模型权重不入库，缺失时由 `src/train.py` 重训；训练失败自动降级为词典 + 规则，问答仍可用。
- 细节见 [NOTES.md](NOTES.md)。

## 方案 B：图谱 + 向量混合 RAG

- 向量库 36,010 点（1024 维 COSINE），图谱 52,918 节点 / 193,847 关系，药品说明书 20,885 种。
- 检索：Cypher 优先、向量兜底；Instruct 前缀编码、实体过滤降级；五状态兜底 ok / empty / safety / clarify / api_error；引用 `[n]` 覆盖校验。
- 向量模型不随仓库，首次启动自动从 ModelScope 下载（约 596 MB）。
- 知识库自动化：watchdog 监听 `data/inbox`、APScheduler 每 10 分钟定时同步、`POST /admin/kb/sync` 手动触发，按文件哈希幂等。

## 验证

| 方案 | 命令 | 说明 |
| --- | --- | --- |
| A | `powershell -File verify.ps1` / `./verify.sh` | 容器健康、数据库连通、图谱完整性、问答回归、四级兜底、自动入库、备份扫描、演示可达 + S1–S4 静态检查 |
| B | `python verify.py`（宿主机执行） | S1–S4 + V1–V8 + VB1–VB12，S1 需调用 `docker compose config`，故不在容器内执行 |

验证输出与截图在 `evidence/`：重启演练（停止时 `ERR_CONNECTION_REFUSED`、恢复后数据不变）、启动脚本一次成功日志、提交历史截图等。

## 数据来源

| 数据 | 来源 | 许可 |
| --- | --- | --- |
| 疾病-症状-药物-检查结构化数据（8,807 条） | 39 疾病百科，经 [QASystemOnMedicalKG](https://github.com/liuhuanyong/QASystemOnMedicalKG) 整理 | Apache-2.0 |
| ICD-10 中文病名（19,515 行） | gitee `binlily/icd10-dictionary-crawler` | Apache-2.0 |
| 疾病-药物补充关系（4,851 条） | Wikidata | CC0 |
| 医药问答语料（10,000 条） | Huatuo26M-Lite、Chinese-medical-dialogue-data 抽样 | 见原仓库 |
| 药品说明书（20,885 条） | 中国医药信息查询平台（dayi.org.cn），遵守 robots | 仅课程研究使用 |

仓库不含 `.env` 真实密钥、数据库卷与模型权重。

## 已知限制

1. macOS 未实测：`up.sh` / `verify.sh` 已做行尾符校验、Dockerfile 按 CPU 架构分流（Apple Silicon 走 PyPI 的 aarch64 轮子），但缺少 macOS 实跑日志。
2. PWA 主屏安装需安全上下文（HTTPS 或 localhost），HTTP + 内网 IP 不弹安装提示；`manifest.json` 与 `sw.js` 已就绪。
3. GitHub 定时备份默认 `BACKUP_DRY_RUN=true`，只打包与敏感扫描，不自动推送。
