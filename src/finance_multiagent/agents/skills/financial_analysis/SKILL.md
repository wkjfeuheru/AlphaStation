---
name: financial_analysis
description: 财务分析：基于已核验事实计算同比、环比、比率与毛利率归因，评估事件对财务的影响，不做估值
version: 1.1.1
allowed-tools:
  - skill_search
  - skill_load
  - read
  - write
  - edit
  - bash
---

# 财务分析（financial_analysis）

按当前 Task Brief，把已核验的输入事实转成**可复核的财务判断**，说明变动幅度、来源与口径。

## 职责边界

- 做：期间比较（同比 / 环比 / 累计转单季）、盈利能力与偿债比率、毛利率变动归因、事件对财务指标的传导。
- 不做：DCF、相对估值、目标价、投资评级（属 `financial_modeling` 与写作节点）。
- 只使用上游已核验事实，不新增取数；缺数据时写研究限制。

## 执行流程

定性解读使用已有的可追溯计算结果。需要重算且当前任务没有计算授权时，记录所需指标和输入，由主 Agent 安排计算。

1. **核对输入**：确认每个事实的期间、单位、口径；累计值与单季值必须分清。
2. **计算变动**：同比、环比、CAGR、累计转单季；写明分母与比较基期。
3. **结构分析**：收入构成、毛利率、费用率、净利率、ROE、负债率的变化方向与幅度。
4. **归因**：把毛利率或净利率变动拆到业务结构、价格、成本三项，能量化则量化，不能量化则标注待核。
5. **事件评估**：区分已验证影响与推测影响，给出影响路径而非结论性预测。
6. **判定 posture**：核心指标齐全 → `review-ready`；缺关键项 → `screen-grade`。

## 计算规范

多公司净利润同比复用 `/opt/fma/calculations/profit_comparison.py`（通过普通 bash 调用）。将上游来源引用放入请求的 companies[].input_refs，并同时传入 bash.input_refs，程序从 `/input/materials.json` 读取冻结原文。明确 current_period、base_period、window；默认 parent_net_profit（合并归母）。缺少币种、合并范围、会计口径或明确期间时报告缺口，不根据查询文字填充。零或负基期、冲突及不可比记录排除；检查结果 status、excluded 和 ranking，不将进程成功等同计算成功。

- 所有公式给出分子、分母与单位，便于复算。
- 百分比保留一位小数，比率保留两位，金额沿用事实原始精度。
- 异常值（分母为零、同比基期为负）必须显式说明处理方式，不得静默跳过。
- 使用授权计算工具或已冻结的计算事实。包内 `scripts/growth.py` 与 `scripts/ratios.py` 提供标准实现。引用新增的 `[CALC]` 数值时保留实际输入、单位、公式和计算回执。未获授权时仅解释已有结果并记录缺口，手算不能作为正式证据。共享源码由发布器从金融建模包组装进本包，不维护第二份源码。通过获准的 `bash` 执行 Python，镜像中的脚本位于 `$FM_SKILLS_DIR/financial_modeling/scripts`；检查 exit_code、timed_out，保留输入与产物。`execute_code` 执行 JavaScript 工具编排，不能直接运行 Python。

## 交付结构

输出结构由系统注入的任务端口契约定义：统一 Memo JSON（memo_type / subject / claims / gaps / posture）。
本包不重复声明字段，也不得新增端口；按上文方法论产出内容即可。
引用格式：取数证据写 `prv:<request_id>`，上游产物写 `art:<id>#<version>`。

## 自检清单

- [ ] 期间与单位与上游事实一致
- [ ] 每个比率都有分母说明
- [ ] 变动归因区分已量化与待核
- [ ] 未出现目标价、评级、投资建议
- [ ] `upstream` 声明的产物版本与实际输入一致

## 参考材料

- `analysis_framework`：财务分析框架与指标口径
- `event_impact`：事件对财务的影响评估路径

毛利率的深度归因（中点分解、残差处理、comparison 声明）单项归属 `financial_modeling` 包，本包只描述变动方向与可复核口径，不做跨包加载。

## 方法加载入口

当前 Agent Harness 使用 `skill_search` 发现获准方法，再以返回的 name、fingerprint 调用 `skill_load`；读取参考资料时另传 reference。只加载本任务授权的版本。以上工具声明不授予权限，实际工具面与任务约束优先。

仍使用绑定技能接口的工作流任务若只提供 `load_skill`，按其实际 Schema 传 reference 读取当前包内资料；不要向该接口传入新接口参数，也不要假定可加载其他包。
