# 方案B_run2 问答性能 benchmark（100 题，串行）

## 口径

- 题目：`questions_100.json` 原样 100 题（同一次评测用的题集，文件随本目录附上）
- 并发：1（串行），避免并发干扰单次耗时
- 指标：服务端 `timings.total`；另记客户端 `wall_ms`（含 HTTP 往返）
- 预热：5 题不计入统计，避免模型首次加载与冷缓存干扰
- 复跑：`python tools/benchmark.py --url http://localhost:8001 --tag B_run2`

## 环境

- Windows-11-10.0.26300-SP0，16 核，Python 3.12.2
- 向量库 36010 点，图谱 52918 节点，向量维度 1024，生成模式 `extractive-mock`

## 汇总

| 指标 | 数值 |
|---|---|
| 样本 | 100 题（失败 0） |
| 平均 | 27.08 ms |
| P50 | 8.46 ms |
| P95 | 69.21 ms |
| P99 | 100.44 ms |
| 最小 / 最大 | 1.69 / 131.64 ms |
| 客户端 wall 平均 / P95 | 43.88 / 96.38 ms |
| 整轮耗时 | 4.41 s |

## 分段耗时（均值）

| 阶段 | ms |
|---|---|
| embed | 58.09 |
| search | 5.41 |
| llm | 0.44 |
| verify | 0.03 |
| cypher | 7.88 |

## 分类均值

| 类别 | 题数 | 均值 ms | P95 ms |
|---|---|---|---|
| case | 4 | 28.53 | 74.6 |
| high_risk | 8 | 2.0 | 2.21 |
| irrelevant | 16 | 60.95 | 67.04 |
| normal_check | 12 | 5.86 | 8.17 |
| normal_drug | 12 | 16.78 | 57.29 |
| normal_prevent | 12 | 8.65 | 15.61 |
| normal_symptom | 12 | 5.53 | 6.44 |
| normal_treat | 12 | 44.31 | 111.29 |
| reverse_diag | 4 | 31.11 | 53.5 |
| vague | 8 | 63.1 | 69.28 |

## 状态分布

- `clarify`：24 题
- `ok`：68 题
- `safety`：8 题

## 结论

本轮 B_run2 串行 100 题平均 27.08 ms、P95 69.21 ms，与 `评测结果_100问_20261126/summary.json` 记录的 B 均 64.8 ms 同一量级；逐题明细见同目录 CSV 与 JSON，可换机器复跑对照。
