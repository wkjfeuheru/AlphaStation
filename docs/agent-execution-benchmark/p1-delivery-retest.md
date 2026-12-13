# P1 六道历史失败题复测

2026-12-12 · DeepSeek Flash High · 真实模型 · 独立合成数据 · 每题一次

**六题均通过严格规则校验**。本轮仅抽取[原始 P1](./p1-report.md) 的六道失败题，保留原始成绩 6/12。原始数表、业务目标、每题限额和模型配置一致。相较首轮，预算估算器、业务精度说明、工具单位、系统提示和结构化交付约束均有更新。[离线验收](./delivery-validation.md)记录了改动。单次复测只能观察组合效果，无法估计各项改动的独立贡献或全题库完成率。

[实验清单](../../output/execution-benchmark/fma-six-xkiz5cq/experiment.json) · [选题入口](../../output/execution-benchmark/fma-six-xkiz5cq/selection.py) · [题面](../../output/execution-benchmark/fma-six-xkiz5cq/schedule.json) · [单位](../../output/execution-benchmark/fma-six-xkiz5cq/units.json) · [交付契约](../../output/execution-benchmark/fma-six-xkiz5cq/delivery.json) · [逐题 CSV](../../output/execution-benchmark/fma-six-xkiz5cq/runs.csv) · [评分对照](../../output/execution-benchmark/fma-six-xkiz5cq/comparison.json) · [SQL 账本](../../output/execution-benchmark/fma-six-xkiz5cq/budget-audit.json)

## 逐题复核材料

题号链接到原始执行记录。金额均为合成测试元。执行时间含模型、工具与重试，另计初始化和清理的总墙钟时间见下表后说明。

| 任务 | 判定 | Token 首轮 → 本轮 | 执行秒数 首轮 → 本轮 | 本轮交付及过程 |
|---|---|---:|---:|---|
| [A01](../../output/execution-benchmark/fma-six-xkiz5cq/A01.json) | 通过 | 14,096 → 12,893 | 10.438 → 6.141 | 归母净利润 84，未放大金额。多查营收、总资产和总负债 |
| [C01](../../output/execution-benchmark/fma-six-xkiz5cq/C01.json) | 通过 | 26,439 → 16,572 | 12.478 → 4.107 | 一次取齐三年营收 1,150、1,400、1,650，无覆盖缺口 |
| [D01](../../output/execution-benchmark/fma-six-xkiz5cq/D01.json) | 通过 | 23,602 → 24,252 | 14.776 → 9.942 | 比率 0.0882、0.0712，排序正确。直接取数后在 JS 中重复取数 |
| [D02](../../output/execution-benchmark/fma-six-xkiz5cq/D02.json) | 通过 | 41,941 → 21,598 | 16.093 → 7.035 | 三行资产及负债正确，工作区 report.csv 和 rows 均通过 |
| [E01](../../output/execution-benchmark/fma-six-xkiz5cq/E01.json) | 通过 | 34,200 → 25,166 | 17.804 → 12.549 | 仅交付入选三只标的增长率 0.2333、0.1800、0.1786，排序正确 |
| [J01](../../output/execution-benchmark/fma-six-xkiz5cq/J01.json) | 通过 | 10,692 → 17,272 | 2.577 → 6.338 | 首次多查营收并遭注入超时。观察到故障后仅重查归母净利润，交付 84 |
| 合计 | 6/6 | 150,970 → 117,753 | 74.166 → 46.112 | 模型请求 32 → 29 |

首轮 A01、C01、D02、J01 均被额度提前截断，J01 首轮未完成重试。本轮平均执行时间从 12.361 秒降至 7.685 秒。计入初始化和清理的六题墙钟合计从 76.476 秒降至 48.814 秒，平均从 12.746 秒降至 8.136 秒。任务完成情况不同，耗时差不能解释为同质量下的加速或 PTC 相对 Direct 的优势。

与[上次四题预算复测](./p1-budget-retest.md)单独对照，A01、C01、D02、J01 从 3 失败、1 未决变为 4 通过，合计 138,887 → 68,335 Token，执行时间 72.226 → 23.621 秒。C01 的历史 E13-02 仍保留待仲裁状态。

## 过程指标与剩余问题

| 微平均指标 | 首轮同六题 | 本轮 |
|---|---:|---:|
| 严格任务完成率 | 0/6 | 6/6 |
| 工具选择正确率 | 16/16 | 8/8 |
| 参数正确率 | 8/16 | 6/8 |
| 精确重复调用率 | 3/16 | 1/8 |
| 系统失败恢复率 | 0/1 | 1/1 |
| 必需事实覆盖率 | 24/25 | 25/25 |

- 业务请求排除检索、加载、程序包装和文件操作。8 次请求的 Schema 均合法。[参数评分](../../benchmarks/execution/scoring.py)的 check_calls 将 A01、J01 首次查询超出所需指标的行为标为 E04-03。建议先离线验证在 [pilot_instructions](../../benchmarks/execution/pilot.py) 中明确仅查询目标字段，保留派生指标必需的输入。
- D01 直接调用和 JS 内 tools.call 对同一查询各实际执行一次，记 E06-01。E01 在直接取数后仅使用沙箱计算。建议离线比较两条路径，验证先确定取数方式、已有完整数据时仅计算的提示能否避免重复。暂未调整生产缓存或调度策略。
- J01 的重试发生在失败后，未计入重复。仅覆盖一种故障、一次恢复，无法推断其余故障的恢复能力。

## 资源和验收边界

29 次模型请求均按 attempt_id 与 SQL 账本核对。输入 113,715，输出 4,038，合计 117,753 Token。预算拒绝 0 次，余额占用 0，未观察到预估输入低于实耗。两个 JS 程序均有清理事件，专用容器、卷和网络已核验无残留。未调用 Judge，未核算人民币费用。

本轮采用规则评分，未新增人工判定。建议先独立复核六题及上述过程异常，再决定是否用统一配置验证完整 12 题。历史成绩和新结果分开保存，20 个真实来源名额仍待核验，未启动 P2。
