# 沙盒执行与结果提交

> 金融计算沿用 `schema_version=2`、`input_refs`、`metrics` 等结果结构。普通 Bash 回执与金融结果是不同对象：进程成功不证明指标有效，必须读取结果文件及其校验状态。

## 执行环境

- 通过普通 write/edit 保存程序与请求，bash 执行；工作区文件持续保留，每次新 Shell，不继承 Python 内存或后台进程。
- 命令仅在离线容器内运行，timeout 为 1—300 秒（默认 120 秒）；Docker 不可用时失败，不回退宿主。
- bash.input_refs 指定已授权来源，`/input/materials.json` 将引用映射到同目录下的只读文件。pointer 相对于对应冻结原文；不可用预览内容或模型抄写的金额替代。
- 工作区位于 `$RC_OUTPUT_DIR`；镜像内技能与计算程序、`/input` 均只读。

## 结果写入

- 结果写入 `$RC_OUTPUT_DIR/result.json`，只输出有限十进制字符串，禁止 NaN / Infinity。
- 必填键：`schema_version`、`input_refs`、`metrics`、`charts`、`assumptions`、`checks`、`limitations`；缺任一项或指标缺 `key`/`value` 会被宿主拒绝。
- 中间计算保留 Decimal 全精度，仅在展示时按 `display_precision` 舍入；不得用已显示值继续计算。
- `metric.input_keys` 按公式顺序引用本执行输入或前序指标，不得前向或循环依赖。

## 图表

- 图表目录：`chart.json`、`data.json`、`chart.png`；ECharts 另加 `option.json`，可选 `chart.svg`。
- `result.json` 的 `charts` 只放图表清单的相对路径字符串，不放 `render()` 返回的字典。

## 提交

- 使用 read 读取输出文件并核验 status、metrics、checks、limitations。净利润同比标准程序还输出 excluded 和 ranking；unavailable 不产生数字结论，partial 明确列出排除项。
- 使用当前授权的交付入口提交结论与真实来源引用，不假定存在 submit_analysis 或 save_analysis 工具。
- 相同调用身份不会重跑；状态不明时停止并上报，不自行重试。
- 执行成功但登记失败时，可从不可变输出恢复登记，不重新计算。
