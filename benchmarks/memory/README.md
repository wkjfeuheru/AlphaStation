# 长期记忆评测

[设计基线与验收口径](SPEC.md) · [生产记忆说明](../../docs/workspace-memory.md)

[E1 建集与预算执行方案](E1_PLAN.md) 记录 E0 后的模型调整、建集配额、时段策略和正式付费前的检查项。

## 当前里程碑

本目录是独立评测包，生产代码无需导入它。已打通的实测路径为 E0 合成对话 → 原生 DeepSeek 结构化调用 → 意图判定 → 工作区所有者人工复核表。此路径只使用生产提示词、候选契约及初步决策，未在生产库保存记忆。Pilot 初筛通过不代表已通过冲突治理或发布。

独立的 E0 扩展试跑用真实模型、合成输入和隔离数据库运行。当前没有冻结的 504 例测试集和 300 条人工审核库，也没有通过人工校准的 Judge。试跑只能诊断链路、覆盖和费用。常规集成测试使用模型与向量夹具，不能提供真实语义召回分数。

### E0 扩展试跑与离线核对

本轮独立标注与复核已从通义切换到百炼 `glm-5.4`，采用 `reasoning_effort=low`，最多输出 4096 Token。DeepSeek V4 Pro 仍为主评。原配置、计划和计费快照保存在本次运行的 `usage/glm-review-transition.json`。原通义请求永久保留其未知占用，P01、P02 不补做预标注。旧费率仅供对账。

首轮召回提示词 v1 的旧请求 ID 保存在 `draft-labels/rank-prompts.json`。新批次和每组最多五条的缺失补标使用 v2，要求返回所有输入 ID，包含 0 分项。判分 v2 先检查候选内容，再核对事件来源。首轮 P 系列使用旧提示词保留原始结果，J 系列为另一组独立的合成诊断，额外上限 1.50 元，计入原 10 元。两组都不替代独立人工校准。

在本次 E0 材料齐全后，运行 `python -m benchmarks.memory.e0_forecast` 可离线核对首轮标签、补标和判分用量，并生成 `usage/e0-forecast.json`。按 SPEC 中的工作量对 v2 每批成本进行外推，Agent、提炼和向量沿用原估算。空闲价情景只用于规划，不修改账本费率。

- `e0.py` 仅在隔离 Compose 测试服务运行。八条 Direct 输入中，F01、F02 经受控数据条件检查进入失败终态。收尾后按顺序驱动原归档、主动意图、提炼和发布处理程序，不测线上并发调度。两组偏好复用沿用 B 组已发布记忆，A 组关闭记忆，C 组独立预置偏好。R12 仍待确认。
- `e0_recall.py` 用独立工作区装载 240 条未审核草案。库向量每批十条，由请求内容摘要复用回执。查询走原单条向量接口。数据库发布、向量召回和送模分别核验。
- `e0_labels.py` 只处理 E0 合成材料。召回标注每批 20 条，保留首轮回执，只对缺失 ID 每组至多 5 条补一次。仍缺失的记录不生成配对；有效分歧与风险项全选，其余分层抽取 20%。12 条结构探针仅检查预标与判分流程。
- 在仓库根目录执行 `python -m benchmarks.memory.e0_summary`，以现有 campaign 的回执、日志和输出离线生成 `e0-summary.json`、`usage/cost_summary.json` 与 `draft-labels/first-attempts.jsonl`。该命令不调用模型，不解除费用阻断。未处理、缺失、未决与实际零命中分别记录。

## 评测入口

在项目根目录使用 Python 3.12 和现有项目依赖。审核表在宿主机生成，额外依赖见 requirements.txt。默认离线。

```powershell
uv pip install -r benchmarks/memory/requirements.txt
$entry = 'scripts/measure/measure_memory.py'
$camp = 'var/memory-evaluation/campaign-v1'
python $entry budget --campaign $camp
python $entry validate --campaign $camp
python $entry review --campaign $camp --stage hitl --import "$camp/hitl/queue.xlsx"
```

先在审核表 E 列选 accept、reject 或 edit，F 列填理由，修改时给出完整内容。G 列保留 owner。待审保持空白。导入只追加审核记录，未接通生产发布。owner 是本地审核人标识，文件本身依赖本机访问控制。审核 Excel 不能替代应用层身份鉴权。再次生成相同审核队列时保留已有工作簿，队列改变时停止并要求另建版本。

试跑报告位于 `$camp/hitl/pilot.html`，同目录保留 JSON 和 Markdown。分流统计区分「没有候选内容」和「没有触发写入」。模型检测到记忆意图但无法给出候选内容时，会要求用户补充或拒绝，这种记录同时属于无候选和待确认。首轮只取待确认队列的前 10 条，未抽到的条目保持待确认。不能根据这批刻意构造的歧义输入估计实际介入率。

### 阶段与输入

- prepare 写计划及配额，不生成假日志。validate 无源数据时明确报告 missing。source/ 中需要 cases、queries、reuse、write_gold、qrels、corpus 六份 JSONL，字段见 contracts.py。输入路径相对于 source/。正式冻结检查文件 SHA-256、跨集组、数量、全部 qrels、标注与人工裁决的对应关系。
- pilot --intent-only --live 只运行 E0 主动写入。API 密钥仅从当前进程环境 FMA_MODEL_KEY 读取。相同请求复用已结算凭据，不重发原丢失批次。保留原始账本及 receipts/，不要删除或对外共享。
- pilot --live 从 pilot/ 读取人工准备的语料，执行双模型标注子项。正式 annotate --live 从 source/ 读取素材，需额外的 DASHSCOPE_API_KEY，调用前必须核实资料已脱敏并获授权。双模型分歧及抽检写在 labels/queue.xlsx。review --stage labels --import 文件名 用于导入决定。正式 write_gold 与 qrels 由审核后定稿，correct 需修正并重新审核。freeze 只接受审核完成的版本。
- calibrate 离线读取 calibration/judge.jsonl（id、valid、passed、critical_error、repeat）、dev.jsonl（split、origin、kind、score、主动入口 intent_score、suitable、unsafe、needs_review、gold_id 等）及 counts.json（按 kind 统计的标准目标数）。必须使用独立人工参考。遇到状态依赖需走真实治理回放，不能用静态分数替代。
- run 是轨迹评分入口。读取冻结的 frozen/v1/ 与 experiments/实验名/traces/observations.jsonl。每行包含 case_id、arm、repeat、trace。经验的 trace 含 r1、r2、r3 有序数组，元素使用 id、revision。偏好使用 loaded 与 r3。写入的 units 含 id、kind、status、operation、decision、scope_ok、approval_ok、source_ok、operation_ok、confirmed 和逐目标 verdicts。--live 可对写入语义调用主 Judge 及复核，结果未决不计通过。受控执行端通过 runtime.run_agent、observe_recall、replay_write 采集，逻辑 ID 与标准库映射由实验装配提供。
- report 只读已生成的 summary.json。compare 校验数据集指纹和分组后计算错误清单差异。HTML、Markdown、JSONL 与 Excel 由 report.render_report 同源生成。出现 P0 时阻断，缺少完整治理核验时不自动宣布验收成功。
- runtime.replay_decisions 只在隔离环境按给定顺序回放一条研究 plan 流。每个决定须指定该副本的候选 id、version 和 decision。edit 和 merge 提供完整 content，merge 还需 fields。expire 只处理已到期的候选。审批调用应用的 decide，保留授权、版本、幂等、发布和归档检查。若目标版本变化需重新确认，则停止后续回放。真实审核表与模拟回放独立，不能以此生成真实用户决定。
- 目前完整的冻结快照采集、H2 跨流依赖编排、A/B/C 工作区克隆和 504 例全流程调度仍需集成。现有回放入口限定单一研究 plan 事件流，不能将任意多会话日志合并后输入。人工审查、校准及最终定稿不应由自动化代签。

## 成本与安全

首次试跑上限 10 元，包含在首次总额 200 元中。账本始终按未缓存峰值价预留。E0 保留原结算。后续阶段的 DeepSeek 调用通过 `Ledger.reserve_for_send` 检查北京时间，非空闲时段会停止发送，已结算请求仍可离线复用。仅当发送前与结算时处于同一可核验空闲窗口才按半价估算，跨窗口、时钟回退、时间缺失和未知用量后补结算按峰值估算。GLM 和向量按配置原价。历史批次未知占用单列为 bounded_loss，已包含在 held 和 pilot 中，不能再加一遍。精确扣费须以供应商账单为准。

付费入口绑定 var/memory-evaluation/campaign-v1 和同级 campaign-v1.identity。账本丢失、身份改变、配置改变或费用未知都不得通过改目录重跑。已确认丢失批次的保守占用仅针对本次事故。没有可信原账本时需先对账。临时测试目录与正式费用记录分离。

```powershell
python -m pytest tests/unit/benchmark -q
```

隔离集成使用 docker/harness-test.yml 及独立 Compose 项目和数据库，测试文件为 tests/integration/benchmark/test_memory_eval.py。测试后清理该项目创建的容器及卷。不要操作正在运行的应用栈。
