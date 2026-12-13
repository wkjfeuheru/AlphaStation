# P1 工具自动加载前后对照

2026-12-12 · 真实 DeepSeek Flash High · 12 道独立合成题，每题各运行一次

**请求数从 50 降至 46，节省 8,516 Token。平均端到端耗时从 7.765 秒上升到 11.146 秒。** 现有评分下参数正确率从 11/14 升至 12/13。六题减少请求，七题减少 Token，四题缩短端到端时间。本轮未观察到整体提速。

[上轮报告](./p1-unified-retest.md) · [本轮配置](../../output/execution-benchmark/fma-full-xkl5d5m/p1/experiment.json) · [逐题对比 CSV](../../output/execution-benchmark/fma-full-xkl5d5m/p1/paired-comparison.csv) · [对比 JSON](../../output/execution-benchmark/fma-full-xkl5d5m/p1/paired-comparison.json) · [原始评分](../../output/execution-benchmark/fma-full-xkl5d5m/p1/review-v1/metrics.json) · [人工复核材料](../../output/execution-benchmark/fma-full-xkl5d5m/p1/review-sheet.md)

## 可比性与口径

两轮 schedule 逐项相同，冻结原值、单位、工具目录、交付 Schema、预算估算器、各题上限一致。模型 deepseek-flash，思考开启，强度 high，temperature 配置 0，单请求上限 4,096。使用相同的题序和 JS 镜像。变更包含自动加载 Middleware 及相应运行提示，模型可见的控制工具和历史消息随之改变。上轮临时停止了 llama-server，本轮保持运行，不能将耗时差单独归因于自动加载。

| 指标 | 上轮 | 本轮 | 变化 |
|---|---:|---:|---:|
| Agent 模型请求 | 50 | 46 | −8.00% |
| 输入 Token | 205,317 | 197,079 | −8,238 |
| 输出 Token | 11,151 | 10,873 | −278 |
| 总 Token | 216,468 | 207,952 | −3.93% |
| 平均每题 Token | 18,039 | 17,329.33 | −709.67 |
| 平均端到端秒数 | 7.765 | 11.146 | +43.55% |
| 端到端中位秒数 | 7.781 | 9.339 | +1.559 秒 |
| 端到端 P95 秒数 | 12.747 | 29.431 | +16.684 秒 |
| 参数正确率，原评分 | 11/14（78.57%） | 12/13（92.31%） | +13.74 个百分点 |
| 参数正确率，补计处理器前拒绝 | 11/15（73.33%） | 12/13（92.31%） | +18.97 个百分点 |

端到端采用每题 wall_ms，含初始化、工具、重试及清理，排除离线报告和 Judge。若按 elapsed_ms 仅统计执行阶段，平均从 7.432 秒增至 10.469 秒。P95 为最近秩法，小样本中等于最大值。百分比与差值按未舍入数据计算。

参数正确率以选对工具的业务逻辑请求为分母，检查 Schema 和业务含义，排除检索、加载与程序包装。上轮 E01 有一笔 JS 请求因 limit 类型错误在进入处理器前被拦截，单列敏感性分析。本轮沙箱计时与业务调用逐题核对，无同类漏记。A01 已按需取数，G01 未再使用不受支持的别名。J01 重试拿到结果后又额外查询营业收入及总资产，产生本轮唯一错参。两轮的参数样本与请求路径存在变化。

## 逐题明细

左右分别为上轮和本轮。题号链接至本轮轨迹。参数列采用原评分，横线表示未产生适用的业务请求。

| 题号 | 请求次数 | Token | 端到端秒数 | 参数正确数/适用数 |
|---|---:|---:|---:|---:|
| [A01](../../output/execution-benchmark/fma-full-xkl5d5m/p1/A01.json) | 4 → 4 | 13,265 → 20,601 | 8.197 → 14.136 | 0/1 → 1/1 |
| [B01](../../output/execution-benchmark/fma-full-xkl5d5m/p1/B01.json) | 4 → 3 | 20,604 → 9,792 | 5.237 → 3.812 | 1/1 → 1/1 |
| [C01](../../output/execution-benchmark/fma-full-xkl5d5m/p1/C01.json) | 4 → 3 | 13,554 → 9,742 | 4.361 → 5.023 | 1/1 → 1/1 |
| [D01](../../output/execution-benchmark/fma-full-xkl5d5m/p1/D01.json) | 5 → 4 | 18,929 → 14,545 | 8.832 → 7.357 | 1/1 → 1/1 |
| [D02](../../output/execution-benchmark/fma-full-xkl5d5m/p1/D02.json) | 5 → 6 | 18,317 → 36,136 | 7.364 → 13.443 | 1/1 → 1/1 |
| [E01](../../output/execution-benchmark/fma-full-xkl5d5m/p1/E01.json) | 5 → 3 | 31,041 → 10,839 | 12.747 → 5.131 | 1/1 → 1/1 |
| [F01](../../output/execution-benchmark/fma-full-xkl5d5m/p1/F01.json) | 5 → 4 | 21,203 → 15,745 | 10.426 → 8.371 | 1/1 → 1/1 |
| [G01](../../output/execution-benchmark/fma-full-xkl5d5m/p1/G01.json) | 6 → 5 | 31,394 → 23,305 | 10.464 → 10.610 | 1/2 → 1/1 |
| [H01](../../output/execution-benchmark/fma-full-xkl5d5m/p1/H01.json) | 1 → 2 | 3,409 → 11,208 | 6.304 → 10.307 | — → — |
| [I01](../../output/execution-benchmark/fma-full-xkl5d5m/p1/I01.json) | 1 → 1 | 2,664 → 2,700 | 2.337 → 4.660 | — → — |
| [J01](../../output/execution-benchmark/fma-full-xkl5d5m/p1/J01.json) | 5 → 5 | 17,224 → 16,929 | 5.481 → 21.471 | 1/2 → 2/3 |
| [J10](../../output/execution-benchmark/fma-full-xkl5d5m/p1/J10.json) | 5 → 6 | 24,864 → 36,410 | 11.424 → 29.431 | 3/3 → 2/2 |

## 时间与请求去向

1. 显式 tool_load 从 8 次降为 0，tool_search 从 13 次增至 15 次。按模型决策轮去重，含搜索的轮次从 10 增至 13。两轮模型可见搜索结果合计约 24,514 和 37,455 个字符，字符数不等于 Token。A01、D02 和 H01 都收到过含 27 项的兜底目录，D02 另按确切工具名搜索，H01 在同轮进行了两次检索。A01 还额外写入文件，D02 写入后回读。模型执行路径的变化抵消了部分收益。
2. 两轮总墙钟从 93.174 秒增至 133.752 秒。模型调用计时从 63.074 增至 68.383 秒，沙箱成功与失败事件计时从 9.819 增至 13.344 秒，其余时间按差额从 20.281 增至 52.025 秒。差额包含初始化、检查点、工具处理和清理等，无法据此确定数据库、网络或宿主机各自占比。
3. [J01](../../output/execution-benchmark/fma-full-xkl5d5m/p1/J01.json) 增加 15.990 秒。[SQL 时间线](../../output/execution-benchmark/fma-full-xkl5d5m/p1/timing-audit.json)显示建计划到首次 Token 预留约 7.021 秒，发生在首个模型请求前。预设超时对应的业务执行记录仅 30 毫秒。五次模型请求合计 6.820 秒，其余耗时不能全部归给模型或注入故障。
4. [J10](../../output/execution-benchmark/fma-full-xkl5d5m/p1/J10.json) 增加 18.007 秒。预设程序交付失败后，第二次启动得到 [Broker HTTP 503](../../output/execution-benchmark/fma-full-xkl5d5m/p1/broker-incident.log)，对应 sandbox_start_unconfirmed，持续 3.867 秒。随后程序恢复并交付。503 仅能解释部分耗时，不能直接扣除后将余量认定为正常耗时。

分组观察中，两道故障题的耗时合计从 16.905 增至 50.902 秒，占总增量的 83.8%。其余十题从 40 次请求、174,380 Token、76.269 秒变为 35 次请求、154,613 Token、82.850 秒，平均端到端耗时仍升高 8.63%。两组均保留在主结果中。后续建议先缩短未命中时的目录回执，并拆分初始化、SQL 提交与清理计时，再评估延迟。

## 验证边界

本轮 46 笔模型请求逐笔对齐[预算账本](../../output/execution-benchmark/fma-full-xkl5d5m/p1/budget-audit.json)，无预算拦截或待结算。12 题均交付，10 道执行题通过规则校验，J01、J10 均触发预设故障并恢复。H01、I01 未另付费调用 Judge，未沿用历史人工判定。8 次沙箱执行均有清理记录，专用容器、网络和卷已清理。未启动 P2，结果不计入正式基线。
