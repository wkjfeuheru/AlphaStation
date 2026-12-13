# P1 统一配置复测与独立复核

2026-12-12 · 12 道独立合成题 · 每题一次 · 未启动 P2

**12 题都有最终交付，人工复核 12/12 通过。** 规则直接判定 9 题通过，H01、I01 由 Judge 判过，G01 因冻结客户端的覆盖缺口进入仲裁。保留自动判定 11 通过、1 未决，禁止将自动报告中的 11/11 解释为全样本完成率。此次独立试评未占用 20 个待核验来源名额，无法代表正式基线。

[实验清单](../../output/execution-benchmark/fma-full-xkjy2l2/p1/experiment.json) · [试题](../../output/execution-benchmark/fma-full-xkjy2l2/p1/schedule.json) · [独立复核表](../../output/execution-benchmark/fma-full-xkjy2l2/p1/review-sheet.md) · [人工标注](../../output/execution-benchmark/fma-full-xkjy2l2/p1/human.json) · [仲裁及对比](../../output/execution-benchmark/fma-full-xkjy2l2/p1/comparison.json) · [初评](../../output/execution-benchmark/fma-full-xkjy2l2/p1/review-v1/metrics.json) · [复核后自动报告](../../output/execution-benchmark/fma-full-xkjy2l2/p1/review-v2/metrics.json) · [逐题 CSV](../../output/execution-benchmark/fma-full-xkjy2l2/p1/review-v2/runs.csv) · [SQL 对账](../../output/execution-benchmark/fma-full-xkjy2l2/p1/budget-audit.json)

## 成绩与资源

| 指标 | 原始 P1 | 本轮 |
|---|---:|---:|
| 人工补齐或仲裁后的完成数 | 6/12 | 12/12 |
| 计入评分的工具选择正确率 | 25/25 | 14/14 |
| 计入评分的参数正确率 | 17/25 | 11/14（78.57%） |
| 精确重复请求率 | 5/25 | 1/14（7.14%） |
| 实际重复执行率 | 4/23 | 0/12 |
| 系统失败恢复率 | 1/2 | 2/2 |
| 模型请求数 | 55 | 50 |
| Agent Token | 256,714 | 216,468（减少 15.68%） |
| 平均执行耗时 | 10.410 秒 | 7.432 秒 |
| 平均端到端耗时，含初始化和清理 | 10.706 秒 | 7.765 秒（减少 27.48%） |

[原始试评](./p1-report.md)与本轮保持原始数表、任务目标、模型和每题资源上限。相较首轮，本轮同时调整了预算估算、精度说明、数据单位、交付契约与取数提示，环境负载也有差异。无法分离各变更的因果效应。两轮均无 Direct 与 PTC 的随机对照。

本轮使用 DeepSeek 官方 deepseek-flash，thinking enabled，high，temperature 配置 0，最大输出 4,096。50 次请求按 attempt_id 完成核验，输入 205,317，输出 11,151，预算拦截和待结算均为零。执行总计 89.188 秒，含初始化和清理 93.174 秒，端到端中位数 7.781 秒、P95 为 12.747 秒。Judge 单列两次请求 1,688 Token。未估人民币金额。

## 新增提示的观察结果

[试评提示](../../benchmarks/execution/pilot.py)要求最小必要取数、批量查询先选路径、已有完整数据时用原值计算、仅补取失败或缺失部分。生产调度、缓存、权限与评分器不变。

与[上轮同六题](./p1-delivery-retest.md)对照，本轮六题仍全部通过。模型请求从 29 次降至 28 次，Token 从 117,753 降至 112,330，执行时间从 46.112 秒降至 44.154 秒。精确重复从 1/8 降至 0/7，参数正确率从 6/8 变为 5/7。两次均有两条多查指标的请求，参数优化尚未验证有效。

- [D01](../../output/execution-benchmark/fma-full-xkjy2l2/p1/D01.json) 直接查询一次后 JS 只计算，未再取数。消耗从 24,252 降至 18,929 Token。
- [A01](../../output/execution-benchmark/fma-full-xkjy2l2/p1/A01.json) 和 [J01](../../output/execution-benchmark/fma-full-xkjy2l2/p1/J01.json) 首次查询仍包含额外的营业收入。J01 超时后按目标单指标恢复。两题最终交付正确。
- [J10](../../output/execution-benchmark/fma-full-xkjy2l2/p1/J10.json) 三次逻辑请求仅一次物理执行。第一次复用是故障恢复所需，第二次复用记为重复。两类预设故障均被观察到且最终恢复。
- [G01](../../output/execution-benchmark/fma-full-xkjy2l2/p1/G01.json) 首次已取得 900、1,080、1,260 三个原值。额外核验用“负债合计”，[parse](../../benchmarks/execution/sources.py) 只识别“总负债”，报 E13-02。最终交付与参考逐行一致。根据用户对整表的通过回复，单列人工通过并保留自动未决。参数及重复统计保留原判。建议经确认后在冻结解析器支持等价词，并单列对照重评。

## 统计缺口与改进建议

[E01](../../output/execution-benchmark/fma-full-xkjy2l2/p1/E01.json) 的 PTC 调用 fin-rev-1 将字符串类型的 limit 写为数字 50。[网关](../../src/finance_multiagent/harness/tools/gateway.py) 在 _invoke 校验参数时拒绝该请求，模型去掉 limit 后成功，未触发额外物理执行。[Tools.invoke](../../benchmarks/execution/runner.py) 仅登记到达处理器的请求，[reconcile](../../benchmarks/execution/pilot.py) 能补齐直接调用，无法从 execute_code 外层决策补齐该子调用。沙箱计时中有两笔，业务清单只有一笔。对首轮、上轮六题和本轮逐题比对，只有本轮 E01 出现该数量差。

这是评测采集边界问题。仅作敏感性分析，若补上这一笔，工具选择为 15/15，参数正确率为 11/15（73.33%），精确重复为 1/15（6.67%）。保留原始评分。建议先在网关校验前登记带程序、请求标识及脱敏参数的逻辑请求，按标识合并结果和物理尝试，再用成功、拒绝、复用三类轨迹回归。未修改设计层代码。

### tool_load 的作用与成本

[工具目录](../../src/finance_multiagent/harness/tools/catalog.py) 的 search 返回候选摘要，load 获取完整 Schema、调用方式和版本指纹，将已加载工具写入会话能力状态。直接调用时还要校验当前授权与契约。已加载且契约未变化时可重复使用。PTC 可在 [execute_code](../../src/finance_multiagent/harness/capabilities/ptc/middleware.py) 的 tools 中指明本次程序所需工具，E01、J10 均未单独调用 tool_load。

8 个模型轮次只发出 tool_load，合计模型耗时 5.495 秒、29,638 Token，含各轮上下文。这些数值不等于可节省的净开销。建议保留权限和契约校验，离线对照单一高置信候选随搜索返回契约、多候选仍显式加载。关注上下文增量、错选及 Schema 拒绝。

## 校准、运行环境和阶段

- qwen4-max 对 H01、I01 的首次结构均有效，输出合法率 2/2，有效人工判定下人机一致 2/2，未决 0/2，错误拒绝 0/2，无效证据引用 0/2。无人工失败样本，错误放行率不可计算。9/12 是任务级规则直接判定占比，缺少逐检查项分母。仍需补充独立正反例，不能声称已通过完整校准。
- Ruff 检查和 205 项单元测试通过。39 项隔离测试首轮过 32 项，其余分批按原配置通过。Docker 的交换空间一度耗尽，隔离沙箱删除请求发生超时。经授权临时停止 llama-server 后启动本轮真实评测，11 次 JS 程序均有清理记录，未见清理 500。两套隔离环境已清理。服务第一次恢复时 NVIDIA 钩子失败，重启同一容器后 Docker 健康，端口 8680 的健康检查返回 HTTP 200。
- 机械外推另 48 题约需 865,872 Agent Token 和 372.696 秒墙钟，不含 Judge、补跑、数据替换与难度差异。该值仅供规划。下一步优先补齐 PTC 拒绝记录、处理 G01 别名和 Judge 反例，设计变更及 P2 均待单独确认。
