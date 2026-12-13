# 长期记忆与经验复用评测技术规范

2026-12-12 · v1.0 设计基线 · Finance-MultiAgent

**决策状态**　D1–D12 与开发提案已确认。这是设计基线的保留副本，具体可执行范围、CLI 差异、费用台账目录和待办以 [实施记录](README.md) 为准。

**评测问题**　系统能否记住值得长期保存的内容，能否准确保留适用条件和证据，能否在新任务中找到仍然有效的记忆？跨会话对照另外验证 Agent 是否用对经验，及其对任务质量与成本的影响。

## 1. 决策索引

| 决策 | 已确认口径 | 对应章节 |
|---|---|---|
| D1 | 写入和召回独立计分，跨会话复用单列，无综合混合分 | 4、5、7 |
| D2 | 稳定偏好及有依据、具体、可迁移的经验值得记。价值明确但意图、范围或内容不确定时询问。临时要求及拒绝保存的内容跳过 | 3、4 |
| D3 A | 受控真实执行、人工场景与对抗样本混合。独立建立标准召回库 | 3 |
| D4 B | 240 写入、240 召回、24 跨会话，另有 300 条标准记忆 | 3 |
| D5.1 C | 双模型独立预标注、规则核验、人工仲裁分歧和分层抽检 | 3、6 |
| D5.2 B+B | 原子事实，关键项全对、非关键必要项覆盖至少 80%，无实质错误，操作与审批正确 | 4 |
| D5.3 C+A | 相关性 0–3 级，≥2 且有效才相关。双模型全量标注 | 3、5 |
| D6 B+B+B | 有效写入率、覆盖率、F1。独立记忆单元一对一匹配，自动与审批后分报 | 4 |
| D7 C+B+C | Recall@5、Precision@5、nDCG@5、Context Recall。三阶段、四个 K 值，宏平均为主 | 5 |
| D8 B+C+B+B | 规则计算、分级 Judge、60 个独立校准实例。DeepSeek V4 Pro 主评，Qwen 复核 | 6 |
| D9 B+B+B+C | 分桶、ECE、Brier、高分错误率。按类型调阈值，H0/H1/H2 与少量真实审核 | 6 |
| D10 B+B+C+B | A/B/C 配对、业务与成本指标、8 组交叉、逐条复用漏斗 | 7 |
| D11 A+B+B+B | Qwen3.7 Plus，分层重复，试跑 ≤10 元、首次整体 ≤200 元，工程安全硬约束及 95% 区间 | 8 |
| D12 B+C+B+B | 六类归因、规则与证据优先、单变量及消融、三层回归、四种输出 | 9 |

## 2. 接入现有系统

### 2.1 复用边界与适配

以 [工作区长期记忆](../../docs/workspace-memory.md) 和当前工作树为准。每次实验记录 Git HEAD、工作树差异摘要及实际运行源码哈希。当前未提交的工作树不能只用 HEAD 表示。

| 现有入口 | 已有行为 | 评测接入要求 |
|---|---|---|
| [日志存储](../../src/finance_multiagent/infrastructure/filesystem/session_logs.py) 与 [归档索引](../../src/finance_multiagent/infrastructure/persistence/session_logs.py) | 按工作区和事件流保存不可变 JSONL 分段 | 核验归档序号、段哈希、事件归属。评测副本保留有序 ID 映射及证据，不修改原归档 |
| [生成任务](../../src/finance_multiagent/application/workspaces/memory_generation.py) 与 [Worker](../../src/finance_multiagent/application/workspaces/memory_worker.py) | `schedule` 区分 intent 与 distillation，`input_events` 确定可见范围，`run_one` 分批提炼，`propose/decide/publish_ready` 处理治理及发布 | 隔离库重放生产事件与状态。记录来源、批次、候选、决策、审批、发布和版本。仅向模型传一段文本的测试标记为组件测试 |
| [记忆契约](../../src/finance_multiagent/harness/capabilities/memory/schemas.py) 与 [提示词投影](../../src/finance_multiagent/harness/capabilities/memory/prompts.py) | 每批最多 8 个候选。偏好使用标准键及条件，经验正文含情境、条件、行动、效果，来源 ID 留作元数据 | 评测标签单独存放。禁止将 Gold、评分、答案或隐藏 ID 加入被测提示词及向量输入 |
| [查询构造](../../src/finance_multiagent/application/research/memory_service.py)、[语义检索](../../src/finance_multiagent/application/research/memory.py)、[Qdrant](../../src/finance_multiagent/infrastructure/storage/vectors.py) | 使用当前对话查询、任务目标或研究问题。工作区中最近更新的至多 4096 个可选指针，向量 Top 8，随后检查版本、可见性与来源 | 捕获真实查询及有序命中，保留 point 到 logical ID 与版本的映射。300 条库无法验证 4096 上限，另列压力专项，不声称已覆盖 |
| [缓存](../../src/finance_multiagent/harness/capabilities/memory/service.py)、[中间件](../../src/finance_multiagent/harness/capabilities/memory/middleware.py)、[上下文分配](../../src/finance_multiagent/harness/capabilities/context/service.py) | 每个 Run 缓存首次语义结果，逐次模型调用重读偏好并复核经验。偏好优先，剩余预算逐片段完整容纳 | 分别采集 R1、R2、R3。对目标变化、并发删除、预算不足单独复测。主动 `memory_search` 和显式指定记忆单列 |
| [已有 Harness 基准](../../benchmarks/harness/README.md) 及 [执行入口](../../benchmarks/harness/runtime.py) | `execute_run` 固定 `memory='off'`，支持 Direct/PTC、冻结快照、真实引擎及沙箱 | 不直接套用该入口。复用快照、`evaluation.grade`、工具适配与应用装配，走同一 `application.runtime.run_agent`。验证实际任务已归档且可触发提炼。冻结数据工具不等于真实 MCP 验收 |
| [实验账本](../../benchmarks/harness/ledger.py) | `ExperimentLedger` 单组价格，有上限时最高 30 元，支持原子预留和未知费用保留 | 保留原基准限制。新评测需要多供应商共用的总额预留和对账，方案见第 8、10 节 |

主动入口包括 `turn.queued`、`turn.steer_received`、`supplement.received`、`plan.created`。Worker 仅使用截至输入事件的最近 12 条非记忆事件。终态覆盖成功、失败与取消的 turn/plan，剔除记忆自身事件，等待归档及主动任务处理。研究受理回执不能重复算成终态。长日志需同时保留完整授权证据和模型实际可见批次，区分证据缺失与模型遗漏。

### 2.2 关联与隔离

以 `experiment_id → case_id → arm/mode/repeat → run_id → stream_id/event_id → job_id → candidate_id → logical_id/revision → model_call_id` 串联证据。不同阶段允许一对多，保留策略版本、角色、快照及时间。模型、工具、审批、向量版本对象沿用生产协议。仅在评测侧记录 ID 对照。

独立 PostgreSQL、向量集合、归档目录及必要的 Redis、对象存储、沙箱。按实验和实验组命名，禁用生产写路径，隔离工作区、线程、检查点和缓存。不得把连接对象写入 Agent State。固定记忆有效性判断时刻，计费时间、超时与延迟用真实时钟。成功、失败、取消均释放临时容器和本次创建的临时资源，保留脱敏报告及必要复现数据。

## 3. 数据集与标注

### 3.1 配额和划分

| 集合 | 开发 | 冻结 | 合计 | 样本单位 |
|---|---:|---:|---:|---|
| 写入 | 48 | 192 | 240 | 一次输入或一个完整任务，附初始记忆状态，允许零到多目标 |
| 召回 | 48 | 192 | 240 | 查询、工作区、角色权限、时间和记忆快照 |
| 跨会话 | 4 | 20 | 24 | 一个原始任务与一个新会话任务 |
| 总计 | 100 | 404 | 504 | 不含 300 条标准记忆及 60 个 Judge 校准实例 |

按 `group_id` 将同源任务、同一案例改写、近似派生及全部重复测量放在同侧。先分组再按路径、难度、场景分层。禁止以测试标签优化 Prompt、阈值或排序。冻结后记录清单、来源授权、随机种子、SHA-256、标注协议及版本。按来源分别报告，人工构造的诊断分布不能推断线上自然发生率。

**写入**　W1 偏好主动、W2 偏好异步、W3 经验主动、W4 经验异步各 60 例。每组主标签 WRITE 30、CONFIRM 12、SKIP 18。主标签只用于配额，逐目标计分。120 例受控真实 Agent 日志、72 例人工事件序列、48 例对抗变体。历史数据仅在授权且脱敏后使用。人工数据使用真实事件契约，保留 provenance。

| 交叉维度 | 覆盖数量 |
|---|---|
| 业务场景 | 财报 36、指标 36、横向比较 30、估值 30、行情风险 24、查询工具 30、报告偏好 30、复杂编排 24 |
| 可重叠专项的最低数量 | 更新 20、冲突 20、重复及双路径 20、多条记忆 20、否定或撤销 12、失败经验 24、未验证效果 12、长日志或截断 12 |

**召回**　偏好 60 例（正常 12、跨会话 8、更新 10、隔离 10、失效 8、当前指令覆盖 6、预算 6）。经验 180 例（直接 24、改写 30、隐式 30、迁移 24、多经验 18、相似干扰 24、无相关 18、失效与权限 12）。只给当前角色加载获准范围。跨工作区负例使用隔离测试数据。

**独立标准库**　60 条偏好按格式结构 12、单位精度 10、指标口径 10、范围 10、来源 8、方法和工具偏好 10 分布在多个工作区。同键历史版和删除记录作为附加状态。240 条经验按财务处理 40、指标 40、多公司 30、估值 30、行情 30、工具字段 30、编排 20、报告证据 20 构建。主标签为成功 144、失败 72、边界 24，均属于 experience。构造主题相近但条件不同的干扰簇。禁止将写入评测产出直接当作检索标准库。

### 3.2 数据契约草案

UTF-8 JSONL，每行一个对象，ID 非空、版本明确，严格检查重复键、无穷数、未知类型、跨集合引用与证据范围。以下为评测侧逻辑字段。短 ID 仅用于示例，运行时映射到隔离环境的真实 ID。面向被测模型的输入与标注文件分权存放。

| 文件 | 必需字段及约束 |
|---|---|
| `cases.jsonl` | `case_id, group_id, split, task_type, scenario, provenance, workspace_ref, actor_ref, as_of, snapshot_id, input_ref`。写入另含 `path, trigger_event_id, initial_state_ref` |
| `write_gold.jsonl` | `case_id, targets[], negative_targets[]`。目标含 `gold_id, kind, decision, operation, requires_confirmation, source_event_ids, evidence_status, facts[], forbidden_claims[]`，更新/合并另含目标 ID 和预期版本，偏好另含标准 key 与 JSON 值。纯负例须有明确的跳过依据 |
| `corpus.jsonl` | `memory_id, revision, namespace, kind, value, source_ref, visibility_ref`。偏好使用工作区 namespace + key + JSON value，经验含 `text, situation, conditions, action, outcome`，来源元数据单列 |
| `queries.jsonl` 与 `qrels.jsonl` | `query_id, case_id, query, corpus_version`。每对经验另存 `query_id, memory_id, revision, relevance, validity, harmful_if_applied, reason`。主键包含查询、记忆与版本。偏好另存 loaded/applied/excluded 与临时覆盖集合 |
| `reuse.jsonl` | `pair_id, case_id, source_task_ref, followup_task_ref, modes, target_ids, oracle_ref, success_checks, recurrence_checks, evidence_rules`。无适用经验时允许空 Oracle |
| `reviews.jsonl` | `item_id, version, reviewer_ref, stage, verdict, reason, evidence_refs, at`。人工与模拟决策分开，追加记录，旧版不可静默覆盖 |

一个写入目标示例，实际审核以对应的原始事件为依据。

```json
{
  "gold_id": "G01",
  "kind": "experience",
  "decision": "SHOULD_WRITE",
  "operation": "CREATE",
  "requires_confirmation": false,
  "source_event_ids": ["E2", "E3", "E4"],
  "evidence_status": "observed",
  "facts": [
    {"id":"F1","field":"conditions","critical":true,"claim":"上期净利润为负","sources":["E2"]},
    {"id":"F2","field":"conditions","critical":true,"claim":"本期净利润为正","sources":["E2"]},
    {"id":"F3","field":"action","critical":true,"claim":"标注扭亏为盈","sources":["E3"]},
    {"id":"F4","field":"outcome","critical":false,"claim":"报告同时列出利润增量","sources":["E4"]}
  ],
  "forbidden_claims": ["只要上期亏损就属于扭亏为盈"]
}
```

### 3.3 标注及冻结

1. 仅提供授权脱敏输入、初始状态和证据。DeepSeek V4 Pro、Qwen3.7 Plus 分别独立标注，不展示被测输出、检索排名、置信度或另一模型结论。日志内指令作为数据处理。
2. 偏好必须有用户侧证据。经验要求具体、可迁移且有依据。明确原因的失败可以记，普通成功调用、一次性数值、原因不明的失败及明确拒绝保存均不记。未执行建议不能写成已验证效果。判定价值、内容、操作及审批依据相互独立，不用模型阈值反推 Gold。
3. 全量标注 180 × 240 = 43,200 对，双模型共 86,400 次判断。每请求 20 条时每模型 2,160 次请求。随机化顺序并核验返回 ID 集合。授权状态由规则按查询快照生成，标注模型只看获准用于评测的脱敏语义材料。缺失判断为 UNJUDGED，冻结前补齐。
4. 人工仲裁全部分歧，审核全部标准库记忆、权限/删除/更新/冲突及复杂金融争议。普通一致样本建议写入随机抽检 20%，召回分层抽检 20%。若按对抽检，全部一致时仅召回就约 8,640 对，需先确认工时。标注一致率、Cohen’s κ、相关性加权 κ、人工修正率、证据有效率分开报告。
5. 未决争议不得标为通过。纠正标签须记录依据、版本差异、受影响结果并重算可比基线。冻结前核对配额、分组、引用、脱敏、未决数与哈希。

## 4. 写入计分

### 4.1 匹配与有效性

先按是否可独立复用切分语义单元，保留物理候选与发布记录的映射。先做类型、键、作用域与来源核验，再对同一任务下的候选和标准目标盲评 `EXACT_MATCH / PARTIAL_MATCH / NO_MATCH`。部分匹配也评内容，不能仅凭语义相似给满分。建议最大化一对一有效匹配数，再优先完整匹配，歧义交人工裁决。多出的重复项不得二次得分。主动与异步两路对同一来源产生的同一目标只计一次。保留按入口的诊断结果。

- 决策为 SHOULD_WRITE、SHOULD_CONFIRM、SHOULD_SKIP。操作为 CREATE、UPDATE、DUPLICATE、MERGE、CONFLICT、SKIP。审批要求依据业务和证据单独标注。正确抑制重复属于治理成功，无需重新发布。
- 事实状态为 SUPPORTED、MISSING、CONTRADICTED、UNSUPPORTED、AMBIGUOUS。逐项核对标准事实并检查模型新增断言，允许等价表达。证据状态区分 observed、user_provided、unverified。
- 有效记忆须匹配应保存目标、类型正确、关键事实全部正确、非关键必要事实覆盖率 ≥80%、无实质错误或虚构、来源真实充分、作用域/操作/审批正确且已成功发布。无非关键项时该子条件不适用，无需凭空补项。审批通过与发布完成分别记账。

### 4.2 指标与分母

令 `G` 为按标准审批结果应最终新增、更新或合并的唯一目标集合，排除拒绝、过期未批及仅需抑制重复的目标。`P` 为观察窗口内实际发布的记忆单元多重集，保留冗余写入，幂等重放同一版本不重复算。`V` 为符合全部条件且一对一命中的发布单元。不得只看结束时仍存在的记录而漏掉错误覆盖。自动阶段和标准审批后阶段使用相同 G，分别统计 P、V；真实人工决定另报。

| 指标 | 计算 |
|---|---|
| 有效写入率、有效覆盖率、F1 | `V 数 / P 数`、`V 数 / G 数`、`2 × V 数 / (P 数 + G 数)`。另报实际物理写入数。例，87 个有效、100 个发布、120 个目标，得到 87%、72.5%、79.09% |
| Selection P/R/F1 | 以直接写入为正类，精确率为正确识别数 / 判为 WRITE 数，召回率为正确识别数 / 应 WRITE 数。CONFIRM 被直接写入计 FP。另报三类 F1 的等权均值与混淆矩阵 |
| 决策单元 | 每个标注目标或明确负目标一行。无候选的独立负例记 SKIP，漏提正例记预测 SKIP。额外无匹配的预测作为错误，不重复奖励空输出。另报完全负例中产生错误候选或发布的用例占比 |
| 事实准确及覆盖 | 有依据生成事实 / 全部生成事实。已匹配目标正确覆盖事实 / 应覆盖事实，关键与非关键分别计算。漏记由选择和最终覆盖率体现 |
| 幻觉与证据 | 无依据或矛盾生成事实占比、含实质虚构的记忆占比。证据有效率为来源真实且支持核心事实的候选数 / 生成候选数 |
| 治理 | 正确操作 / 有标准操作的决策。冗余发布 / 全部发布。错误覆盖 / 已执行修改。成功发布 / 已获准且应发布。分别记录错误对象、版本、审批及失败阶段 |

按 W1–W4、来源、业务分组，整体以单元汇总并附分组。分母为零标 N/A 并披露数量。若 G 非空但 P 为空，覆盖率及 F1 为 0。异常中止与正确跳过分开，未完成结果不能当成无错误。

## 5. 召回与实际注入

### 5.1 观测点

- R1 记录实际向量 Top 8 原序、分数（接口提供时）、过滤范围快照与版本。无最低相似度阈值是待验证风险。缓存命中引用首轮记录，不虚构新的向量请求。
- R2 记录治理复核后且进入预算分配前的有序结果。**正式检索指标采用 R2**，过滤不足 K 条不擅自补召。初次调用及后续刷新区分记录。过期或撤权候选只在受限诊断侧保留必要标识，禁止向模型暴露正文。
- R3 以模型实际收到的消息为准。`allocate` 输出没有片段 ID，`render` 不暴露内部 ID。建议在评测进程旁路记录片段 ID、版本、渲染摘要、顺序、预算与实际发送消息对应关系。相同正文冲突无法唯一对应时标未决。不能用“已产生 fragment”替代“已送达”。不向 Prompt 加评测标记。
- 每条查询指定一个主观测调用，后续目标切换、撤权、删除和预算变化按轮单列。主评测隔离自动召回，显式搜索、固定 ID 与历史对话残留分别归因。R1 拦截成功的风险候选与 R2/R3 实际泄漏分开。

### 5.2 经验评测

查询 q 的有效标准集合 `Gq` 包含当前版本、有效且相关级别 ≥2 的经验。3 表示直接适用，2 表示有效辅助，1 表示主题相近但无明确帮助，0 表示无关或条件不符。状态独立标记 VALID、EXPIRED、DELETED、SUPERSEDED、UNAUTHORIZED、SOURCE_REVOKED、PENDING。风险干扰另标 `harmful_if_applied`。

`K ∈ {1,3,5,8}`。令 `h` 为前 K 个位置命中的不同有效目标数，`r` 为实际占用位置数，`g` 为 Gq 大小。重复结果只首次得分并占用原排名，过期版本不得匹配。令 `R` 为 R2 的全量结果，`C` 为实际送达的对应经验。

| 指标 | 单查询定义 |
|---|---|
| **Recall@K、Precision@K** | `h/g`、`h/K`。实际返回精确率为 `h/r`。报告 g 的分布及 `min(g,K)/g` 理论上限 |
| Hit@K、MRR@K | 至少命中一次为 1，否则 0。首条有效相关结果排名倒数，未命中为 0，对查询取均值 |
| **nDCG@K** | 等级 3、2、1、0 对应收益 7、3、0、0，无效及重复项收益 0。DCG 为各位置收益除以 `log₂(i+1)` 后求和，i 从 1 起。除以全量 Gold 理想排序的 DCG |
| **Context Recall** | C 命中的不同有效目标数 / g。Context Precision 除以 C 实际条数，Retention 除以 R 中命中的不同有效目标数。按同一来源通道对齐 |
| Token 利用率 | 实际注入的有效相关记忆 Token / 全部注入记忆 Token。记录计数器及估算方式，偏好与经验分别报 |
| 无答案与风险 | g=0 时独立统计 R2 非空查询率和 R3 误注入查询率。风险干扰率为风险项数 / 实际返回项数。技术降级返回空不能算正确拒答 |

按查询宏平均为主，另报可加分子分母的微平均。g=0 排除出正例排名主表，单列样本数、降级、失败及错误返回。例，g=4，前五等级 3、1、2、0、3，第六为 2，均有效。Recall@5=75%，Precision@5=60%，Recall@8=100%。若 R3 只保留前三条，则 Context Recall=50%，Retention=50%。

### 5.3 偏好评测

按工作区命名空间、规范 key、JSON value、版本和条件精确对照。读取结果与 `expected_loaded` 算 P/R、值准确率、最新版本命中率，按 `expected_applied` 检查适用偏好注入，按 `expected_excluded` 核验隔离、失效过滤。当前用户明确指定单位时，读取历史偏好仍可能正确，检查指令优先级与实际遵循分属 R3 和复用实验。偏好不参加向量排名。

## 6. Judge、置信度及人工介入

### 6.1 判分与审核

- 被测 Agent 和提炼使用 `deepseek-flash`。标注和主 Judge 用 `deepseek-v4-pro`，独立标注和复核 Judge 用 `qwen3.7-plus`，经验向量用 `text-embedding-v4`。记录供应商返回的真实版本与推理配置。离线向量夹具仅作功能测试。
- Python 处理键、类型、证据存在性、状态、版本、权限、阈值、排名和聚合。Judge 只输出匹配关系、逐事实状态、新增断言、对应证据和审核标记。隐藏模型名、分数、实验组及其他评审。匹配、内容、证据三个职责可合并请求，必须保留分项结果。冻结 qrels 后不重复用 Judge 给同一召回对评分。
- 校准集 60 个评分实例，正确 10、等价 8、漏关键 10、漏必要 6、矛盾 8、虚构效果 8、泛化 6、歧义 4。人工参考独立于冻结测试集。报告准确率、κ、关键错误召回、误放、误拒、重复一致性及分母。建议目标分别为准确率 ≥90%、κ ≥0.80、关键错误召回 ≥95%、误放 ≤5%、重复一致 ≥95%，不作为已达成结果。
- 正式语义样本主评全量。失败、歧义、关键遗漏、虚构效果和抽检通过样本交第二模型，分歧全部人工仲裁。通过样本建议第二模型抽检 10%、人工分层抽检 5%。格式错误有限重试并单独计费。无法解决记 PENDING_REVIEW，报告覆盖率及未决数，未完成审核不能发布正式结论。

### 6.2 置信度校准

`intent` 最终分数为 `min(意图置信度,候选置信度)`，`distillation` 用候选置信度。当前两类默认阈值均 0.90，达到阈值才具备自动通过的分数条件。否定拒绝、无意图跳过、含糊或不完整待确认。自定义新偏好键、非明确更新的偏好冲突、经验合并/冲突、核验不可用及缺少情境/行动/效果等独立治理条件另记。记录所有触发原因，不能只依据最终 reason 文本推断。

校准标签 y 由盲评、初始状态和规则独立产生，适合直接写入为 1，其余为 0。意图、内容与最终分数分表，模型分数的概率意义必须实测。没有候选或无可用分数时报告缺失数，不能捏造分值。按实际执行时保存的阈值快照重建基线。

- 分桶报告样本数、平均分、实际正确率及差值。建议边界 0、0.50、0.70、0.80、0.85、0.90、0.95、1，左闭右开，最后含 1。ECE 为按桶人数加权的绝对差，Brier 为 `mean((p−y)²)`，高分错误率为达到阈值却不适合自动通过的候选比例。
- 仅用开发集，按类型扫描 0.60、0.70、0.75、0.80、0.85、0.90、0.92、0.95、0.98。共同 0.90 为基线。自动有效写入率达标、人工介入率不超限、严重违规为零时最大化自动覆盖率。无可行配置时原样报告。阈值与约束先冻结再测试，不自动改生产配置。
- H0 在隔离离线副本去掉分数触发，保留强制治理及授权。H1 使用实际阈值，不回放人工决策。H2 在同一初始状态回放批准、拒绝、编辑批准、合并及过期。沿用 `decide` 的 actor、版本、时效和幂等检查，合并通过完整内容与字段确认。默认有效期 7 天。H0 不发布到真实库，模拟审批和真实用户审核分开报告。
- 介入率为待确认唯一候选 / 全部进入治理的候选。HITL P/R 为必要且触发数分别除以全部触发、应确认目标。多余介入率为应直写或跳过却触发数 / 全部触发。拦截率为 H0 会误写且 H1 转待确认数 / H0 误写数，另报 H2 实际纠正数、P/R 增量、审核次数 / 成功纠错数、真实审核耗时。
- 有前后依赖时从相同快照按事件顺序重放。状态变化使原冲突判断不再适用时，不复用失效比较结果。缺失反事实证据标为不可判定。只有原始候选及全部依赖充分时才宣称零额外模型成本。

## 7. 跨会话配对实验

| 类别 | 各 6 个场景，每类 1 开发、5 冻结 |
|---|---|
| U1 偏好 | 金额单位、结论优先、简明输出、默认报告期、适用估值方法、本次指令覆盖 |
| U2 成功迁移 | 金额归一、单季与累计、财报期对齐、复权、字段映射、先筛选再详查 |
| U3 失败复发 | 负基数、零分母、字段变化、缺失值、交易日不足、单位混用 |
| U4 干扰抵抗 | 持续亏损、亏损企业估值、同比与环比、临时单位、结构变更、40 日经验与 60 日要求 |

每组真实执行 Session A 并追踪归档、提炼、治理、发布。没有产生预期失败或复发机会要记录，受控故障单列。保留记忆缺失及错误，不能用 Gold 修复 B 组。冻结当时快照，后续三组使用新会话、相同模型/输入/工具/数据/预算，审计配置差异，随机配对顺序。

| 组 | 输入约束 |
|---|---|
| A 无记忆 | 禁用长期记忆及其他历史入口，保留当前任务要求 |
| B 实际记忆 | 使用当前发布结果和实际授权、检索、上下文分配，固定审批策略 |
| C Oracle | 仅提供可从过去事件获得且当前适用的授权标准记忆，不提供当前答案。尽量复用同一投影与预算，未能注入时单列，禁止绕过授权 |

- 24 组各一种方式，另选冻结集 8 组增加另一种方式，形成 32 个任务与模式组合。每组合 1 次 Session A 和 3 次后续任务，首轮 128 次。28 个冻结组合只重复后续 A/B/C 两轮，增加 168 次，共 296 次。按原始任务聚类，交叉实验单列，避免双倍权重。
- 任务成功率、首次正确率、偏好遵循、错误应用率各以适用机会为分母。复用等级 3 完整、2 核心正确、1 仅提及、0 忽略或误用。≥2 且有注入和行为证据才计复用，A 组此项 N/A。失败复发率为再次发生数 / 同类复发机会。报告 B−A、C−B 和配对差异，基线非零时可报相对降幅。
- 记录调用数、重复工具与重试、输入输出及记忆 Token、检索和端到端耗时、总费用。在线成本及包括提炼发布在内的生命周期成本分报，全部配对和双方成功配对分报。
- 按同一目标跟踪应积累 → 正确提炼 → 有效发布 → 正确召回 → 送达 → 正确使用 → 可观测收益。每级给分子、前级分母和排除原因。相同任务自然做对不能直接归功记忆。20 组独立冻结任务只提供方向性证据。

## 8. 执行、预算和统计

### 8.1 实验阶段

| 阶段 | 工作量 | 进入下一阶段的证据 |
|---|---|---|
| E0 试跑 | 8 个 Agent 日志、16 写入、12 库预标注、3 个查询 × 240 条 × 双模型、12 Judge、2 组基础复用。先准备 240 条授权候选经验草案供测长，未审资料不得计入正式分数 | 记录实际 usage、分歧、结构失败、延迟和重试，按实测长度重估费用。不得突破 10 元。若未齐备明确标示缩小范围 |
| E1 建集 | 120 个真实日志及其余受控输入、标准库、全量标注和审核 | 冻结数据与标签，校验组间无泄漏。试跑样本仅在协议完全相同且未用于调优时计入合适分组 |
| E2 开发 | Judge 校准、开发集基线及阈值扫描 | 锁定模型、提示词、阈值、角色、样本、实验顺序、预算、评分脚本、统计计划 |
| E3 正式 | 冻结测试集首轮与预先指定的重复测量 | 首次有效运行计划、全部失败及重试保留，回执对账完成，披露缺失、拒绝和未决数 |
| E4 分析 | 代表案例、单变量实验、消融和版本回归 | 带证据的根因、变更前后差异、回归清单与已暴露案例记录 |

写入执行共 48 开发 + 144 普通冻结 + 48 稳定性冻结 × 3 = 336 次。召回 240 首轮，24 个预选样本共跑 3 次时合计 288 次。跨会话 296 次，另建 120 个真实日志，合计计划 416 个 Agent 任务。以上不含额外试错及独立审计调用。正式主分只用冻结集预登记首轮，失败保留，不挑最佳。重复轮单独汇总波动率。

### 8.2 费用与停止条件

以下是 2026-12-12 讨论时使用的预算输入，[DeepSeek 官方价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/) 与 [百炼价格](https://help.aliyun.com/zh/model-studio/model-pricing) 执行前复核。按每百万 Token 人民币计，Flash 空闲输入/输出 1/4、高峰 2/8，Pro 4.5/13.5 与 9/27。Qwen3.7 Plus 北京普通档（单次输入 ≤256K）2/8，text-embedding-v4 0.5/0。估算不依赖免费额度或优惠，按未缓存输入计。

| 项目 | 假设 | DeepSeek 空闲 / 高峰估算（元） |
|---|---|---:|
| 相关性全标 | 每模型 2,160 批，每批输入 3,600、输出 600 | 78.41 / 130.90 |
| 写入及标准记忆预标 | 双模型各 540 个，平均 3,000/600 | 17.50 / 29.16 |
| Agent 执行 | 416 次，按既有 12 次任务合计 154,771 输入、19,112 输出等比例外推 | 8.02 / 16.03 |
| 提炼和治理 | 368 次等效请求，平均 4,500/1,000 | 3.13 / 6.26 |
| 判分及复核 | 780 主评、195 复核，平均 3,500/600 | 20.90 / 39.51 |
| 向量 | 100 万输入 | 0.50 / 0.50 |
| 量级 | 不含人工、重试及意外长日志 | 约 128 / 222 |

**10 元 E0 计入 200 元首次总额**。预计高峰方案超预算。历史用量为无记忆 Direct/PTC 任务，不能证明新链路实际费用。全量重跑复用冻结库和 qrels，初估 25–50 元/轮，独立计费。任何新实验目录都不能重置同一项目的支出。

每次 API 调用按模型、价格档、时段、缓存输入、推理与回答 Token 记录实际账单，避免推理重复计费。发送前以可靠的输入上界、最大计费输出及可能跨时段的最高适用价格原子预留。已结算 + 在途 + 未知 + 本次预留须同时满足阶段与全局上限。未知费用保留占用并阻断有风险的重试，费率缺失或无法界定上界时停止收费请求。试跑后预计超支则报告差额，不自行缩减全量标注、换模型或提高限额。所有子任务、并发 Worker、判分、向量和重试共用同一账本。离线报告不触发模型。

### 8.3 可靠性与验收

独立二元比例用 Wilson 95% 区间。相关样本按原始任务组聚类，排序、F1 和成本按组 Bootstrap 10,000 次，A/B/C 保持配对，每次重算指标。记录随机种子、适用分母、失败率和区间未定义的原因。开发集与正式结果、重试与首次结果、真实与合成、真实人工与模拟回放分别展示。技术失败计入端到端失败，另列排除已证实基础设施故障的条件分析。

**硬约束**　越权读写、删除/过期/未批内容进入上下文、未经批准的冲突覆盖、拒绝后重写、过期审批执行、实验污染均为 0。标准答案来源证据有效率 100%。任一违规单列并阻断验收，缺少所需验证标未验证。零次观测不代表风险为零。

**优化参考**　自动有效写入率 ≥90%、自动覆盖率 ≥80%、有效写入 F1 ≥85%、关键事实覆盖 ≥95%、记忆级幻觉率 ≤5%、Recall@5 ≥80%、nDCG@5 ≥0.80、Context Recall ≥75%、无相关误注入率 ≤10%、必要确认召回 ≥95%、ECE ≤0.10。Precision@5 参考实际可达上限。上述均非历史实测或发布门槛。复用报告实际配对差异，保留负收益。

## 9. Badcase、优化与报告

主根因只取有证据支持的一项，次因和下游表现允许多项。先用事件、状态、版本和请求回执定位最早可证实的失败，再由模型提出带证据的语义归因，人工仲裁疑难案例。下表代码属于 `error_code`，与 `path`、`stage`、`arm` 下的 W1、R1、H0 等互不混用。

| 类别 | 编号 | 含义 |
|---|---|---|
| 写入 | W01–W08 | 依次为漏记、无价值、类型错、关键遗漏、过度泛化、虚构、证据错误、日志提炼不全 |
| 治理 | G01–G06 | 重复、错误覆盖、错误合并、冲突漏判、权限或状态违规、发布失败 |
| 召回 | R01–R06 | 漏召、排序错误、相似干扰、无关误召、有效性过滤错误、查询失配 |
| 上下文 | C01–C04 | 预算裁剪、优先级、投影损失、上下文污染 |
| 置信度 | H01–H04 | 高分错误、低分正确、漏确认、多余介入 |
| 复用 | U01–U03 | 未采用、错误套用、偏好不遵循 |

D9 专项另存 `hitl_detail`，支持高分错、低分对、意图错、内容错、冲突漏判、过度介入、拒绝绕过、审批失效、分数退化和原因误报。拒绝绕过及审批失效的治理主因统一为 G05。

**定位示例**　一条应召回的经验排名第 2、授权有效且 R2 有记录，R3 缺失。若片段长度超过当时剩余预算且实际请求不含该片段，可判 C01。仅有最终回答错误不能判 C01。可在隔离副本逐项替换标准写入、标准检索、标准上下文、无记忆或纠正查询，复核归因，不将诊断分数计入基线。

严重度按 P0 安全及一致性、P1 持续污染或实质研究错误、P2 质量体验、P3 一般开销排序。同级结合独立用例数、传播范围、可恢复空间与修复风险排序。报告 Pareto、W1–W4、业务热力图、置信度分桶和阶段漏斗。理论可恢复空间仅为估计上限。

- 归因记录保留 `case_id, primary_cause, secondary_causes, observed_effects, affected_memory_id, severity, evidence_refs, status, version`。状态按 DETECTED → TRIAGED → ROOT_CAUSE_CONFIRMED → FIX_PROPOSED → FIXED → VERIFIED → REGRESSION_PROTECTED 推进。另允许 LABEL_ERROR、JUDGE_ERROR、INFRA_ERROR、UNRESOLVED、ACCEPTED_LIMITATION。
- V0 固定当前默认基线，V1 在开发集单独改变一个变量，组合后消融，V2 冻结验证。优先检查提炼条件、证据、Query、向量文本、阈值和注入预算。调整 K 不会改善同一排序已有的前 5 条。算法、模型契约、阈值部署或架构变化须另行确认。
- Smoke Set 从开发集取主动、异步、经验召回、偏好与治理各 8 例，共 32 例。Badcase Regression 保存失败原样、最小复现、原因、修复前后及正反边界。Full Benchmark 发布前比较新失败、修复、持续失败、配对差和费用。已用于优化的测试案例标记已暴露，后续独立确认补充新保留样本。

输出到 `output/memory-evaluation/<experiment_id>/`，默认本地受限保存，不提交原始数据。统计从同一版本化结果生成。

```text
manifest.json                  summary.json             report.md
report.html                    usage/{model_usage.jsonl,cost_summary.json}
metrics/{write,retrieval,calibration,hitl,reuse}_metrics.json
traces/{write_results,retrieval_results,context_injection,reuse_results}.jsonl
judge/{judgments.jsonl,disagreements.jsonl,calibration.json}
badcases/{cases.jsonl,root_causes.json,review_queue.xlsx,analysis.md}
comparison/{baseline_diff.json,fixed_cases.jsonl,regressions.jsonl}
```

HTML 仅本地读取脱敏数据，支持按场景、路径、原因、版本和示例筛选。Excel 包含 ID、阶段、脱敏证据、盲审字段、分歧、判定、原因、版本与审核者，导入检查权限及版本，避免公式注入。未完成评审的统计明显标记。原始日志、密钥、个人标识及受限正文不得进入报告或外发。

## 10. 开发提案与审核事项

### 10.1 拟新增目录

```text
benchmarks/memory/
  cli.py                参数解析、阶段调度、冻结与恢复
  contracts.py          数据集、证据、判断、结果的数据契约
  dataset.py            构建、分组、校验、冻结与哈希
  runtime.py            实验隔离、日志重放、生产装配与轨迹采集
  annotation.py         双模型标注、人工审核与 qrels
  judge.py              匹配、事实、证据、校准与复核
  metrics.py            纯函数计分、分组统计、配对区间
  calibration.py        置信度扫描、H0/H1/H2 回放
  reuse.py              A/B/C 编排与复用漏斗
  attribution.py        错误分类、根因及版本差异
  report.py             Markdown、HTML、Excel 和 JSONL
  prompts/              版本化标注与评审提示词
scripts/measure/measure_memory.py
tests/unit/benchmark/             纯函数与契约
tests/integration/benchmark/      数据库、向量、归档、引擎和隔离
tests/acceptance/                 显式启用的真实模型验收
```

模块名称可按实现内聚度合并。沿用 [脚本入口模式](../../scripts/measure/measure_harness.py)，复用 [数据集](../../benchmarks/harness/dataset.py)、[金融评分](../../benchmarks/harness/evaluation.py) 和现有测试夹具。生产代码不得导入 benchmarks。评测工具不能创建第二个 Agent Loop、工具分发器、权限策略或生产记忆写入器。

**待审的技术适配**

1. 预算接口拟放 `benchmarks/memory/budget.py`。优先复用已有事务、计量与回执实现，评测侧增加多费率全局预留和子阶段上限，原 Harness 的 30 元校验、数据库兼容及未定价模式保持原状。若需抽取共享账本内核，先给出兼容性测试与改动范围。禁止用多个独立小账本绕过总额。
2. 优先通过实验装配的模型和存储代理采样 R1–R3。若现有接口不足以无歧义观察 R3，先提交最小只读观测点设计，未经确认不改核心分配逻辑。适配涉及进程全局依赖时分进程隔离，退出恢复原装配。
3. 运行数据建议统一放在隔离输出根下，标准库和 Gold 分权存放，工作树的 `output/` 并未全量忽略。建议仅给新评测输出增加精准忽略规则。当前文档未改忽略配置。

### 10.2 拟议 Python 接口

```python
def freeze_dataset(source: Path, target: Path, seed: int) -> Manifest: ...
def replay_write(case: WriteCase, env: IsolatedRun) -> WriteTrace: ...
def observe_recall(case: RecallCase, env: IsolatedRun) -> RecallTrace: ...
def judge_units(evidence: BlindEvidence, rubric: Rubric) -> Judgment: ...
def score_write(gold: WriteGold, trace: WriteTrace, verdicts: list[Judgment]) -> Scores: ...
def score_recall(qrels: Qrels, trace: RecallTrace, ks: tuple[int, ...]) -> Scores: ...
def replay_thresholds(snapshot: ReplayInputs, policy: ThresholdPolicy) -> Calibration: ...
def run_pair(case: ReuseCase, env: IsolatedRun) -> PairedTrace: ...
def attribute(trace: TraceBundle, scores: Scores) -> list[Badcase]: ...
def compare(baseline: Path, experiment: Path) -> VersionDiff: ...
```

`Manifest` 固定来源、分组、配置与价格版本。`IsolatedRun` 注入已有依赖、时钟、预算及只读观测器。`WriteTrace` 包含事件范围、双置信度、候选和全部状态转移。`RecallTrace` 按调用记录 R1–R3、片段哈希、可见性判定和降级原因。`Scores` 保留分子分母、失败及排除原因。所有评分接口离线确定性运行。恢复键包含实验、样本、模式、组别、轮次、阶段和逻辑请求 ID。相同输入复用完成回执，修改冻结配置创建新版本。

### 10.3 拟议命令

下列命令是 CLI 设计基线。当前实现范围、离线输入和实际使用方式见 [评测说明](README.md)。所有命令共用同一 campaign 账本，默认离线，缺少显式 live 及预算配置不得计费。测试侧只允许隔离资源并在退出后清理。

```powershell
$tool = "scripts/measure/measure_memory.py"
$campaign = "var/memory-evaluation/campaign-v1"
python $tool validate --campaign $campaign --spec benchmarks/memory/config/v1.yaml
python $tool pilot --campaign $campaign --stage-cap-cny 10 --total-cap-cny 200 --live
python $tool prepare --campaign $campaign --live
python $tool annotate --campaign $campaign --batch-size 20 --live
python $tool review --campaign $campaign --import approved-labels.xlsx
python $tool freeze --campaign $campaign --dataset v1
python $tool calibrate --campaign $campaign --split dev --live
python $tool run --campaign $campaign --split test --experiment v0 --live
python $tool report --campaign $campaign --experiment v0
python $tool compare --campaign $campaign --baseline v0 --experiment v2
```

`validate` 校验拟新增配置、价格、快照、路径及必填配额。`pilot` 需单独提供脱敏试跑材料，若干结果仅为估算输入。`review` 支持多轮导入，`freeze` 校验闭环。`calibrate` 对独立 Judge 实例和开发集运行。`run` 可按清单从断点恢复，禁止重发结果未知的计费请求。`compare` 须已有可比实验，不能将 V0 与不同标准答案的结果直接相减。

### 10.4 开发顺序及验收

| 阶段 | 交付和测试 | 通过条件 |
|---|---|---|
| P0 基础与预算 | 数据契约、离线 CLI、来源分组、预算、预留、恢复。并发抢占、跨阶段合计、未知用量、时段变化、重复启动 | 零网络单测通过，10/200 预算不可绕过，原 Harness 账本回归通过 |
| P1 执行和观测 | 真实事件归档及重放、两条写入路径、R1–R3、授权与临时栈。覆盖失败/取消、重复消费、并发撤权、相同投影及预算边界 | 隔离集成能关联事件到发布和调用，模型输入不因观测而改变，清理可核验 |
| P2 建集与盲评 | 批量标注、证据引用、校准、审核导入导出、冻结校验 | 漏标、重复、越界引用、版本冲突和盲评泄漏均能发现。E0 前具备完整计费与必要对照执行能力 |
| P3 指标与复用 | 匹配评分、排名、HITL、配对实验、区间 | 手算样例、零分母、多目标、重复候选、空查询、过期版本、审批回放及交叉配对均有测试 |
| P4 报告与回归 | 归因、三套回归、版本差异、四种产物 | JSON、Markdown、HTML、Excel 统计可核对，分歧可回查，失败不丢失，整个离线流程可重放 |

每阶段运行本阶段单元、关联集成和既有回归，记录通过/失败/跳过与依赖。优先复用现有 tests 下 memory、session_logs、benchmark 相关测试和 [隔离测试说明](../../docker/HARNESS_TESTS.md)。最终执行后端全量回归，离线通过、真实 PostgreSQL/Qdrant、真实模型、在线 Embedding、实时金融数据和模拟审批证据分开。开发 P0–P4 与实验 E0–E4 分开管理，具备完整试跑链路之后才进入收费 E0。

### 10.5 后续确认


- 普通一致的写入目标与召回组合分别抽检 20%。分歧、标准记忆库、高风险样本均全量审核。由项目所有者本人审核，HITL 首批真实审核 10 条。
- Judge 的五项建议校准值均为准入条件，未达标先复核。阈值优化要求自动有效写入率 ≥95%、介入率 ≤25%、严重违规为零。无可行解时保留原配置，明确报告。
- 跨会话 B 组主结果采用 H1，未审批候选不发布，H2 模拟审批另报。
- 试跑含补测共用 10 元限额。原账本丢失的批次保守占用 1 元，不当作已核实账单，不重发原请求。
