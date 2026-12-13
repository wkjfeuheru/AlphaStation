---
name: evidence_research
description: 证据研究：经数据网关取数并汇编为可核验的事实清单，登记缺口，不做判断与估值
version: 1.0.3
allowed-tools:
  - skill_search
  - skill_load
---

# 证据研究（evidence_research）

服务于 `fetch` 节点：把本次可取得的原始数据整理成**可复核的事实清单**，为下游财务分析、估值与写作提供唯一可信输入。

## 职责边界

- 只产出事实与来源，不产出结论、评级、目标价或估值判断。
- 每个数值必须来自本次工具返回的 envelope，保留 `request_id` / `source` / `fetched_at` / `pit_quality`。
- 工具失败或端点不可用时，登记缺口，不得用记忆、旧缓存或推测补齐。
- 用户附件经文件工具只读引用，不得写入知识库。

## 执行流程

1. **确认口径**：标的六位代码、`as_of` 研究截点、币种与单位（元 / 万元 / 元每股）；日期取用户输入，不自行推测。
2. **选择工具**：按能力组取数，同一能力只用一条来源，避免双源冲突。
   - 行情与估值快照 → 行情类工具
   - 报表与财务指标 → 财务类工具
   - 公告、研报、纪要 → 文档类工具
3. **逐条登记事实**：一条事实对应一个可独立引用的数值；同一指标跨期间拆成多条。
4. **登记缺口**：端点不可用、字段缺失、单位不明、报告期不覆盖 `as_of`，均写入 `gaps`。
5. **判定 posture**：核心财务与行情齐备 → `review-ready`；仅有部分证据 → `screen-grade`；无可用数值 → `blocked`。

## 事实字段

| 字段 | 说明 |
|---|---|
| `fact_id` | 稳定标识，形如 `fact_revenue_2025q3` |
| `name` | 指标标准名，与工具返回字段对应 |
| `value` | 数值，保留工具原始精度，不四舍五入 |
| `unit` | 单位，必须显式 |
| `period` | 报告期或快照时点 |
| `source` / `request_id` | 来源与溯源标识 |
| `fetched_at` | 获取时间 |
| `pit_quality` | `strict` / `snapshot_only` / `unknown` |

## 交付结构

输出结构由系统注入的任务端口契约定义：统一 Memo JSON（memo_type / subject / claims / gaps / posture）。
本包不重复声明字段，也不得新增端口；按上文方法论产出内容即可。
引用格式：取数证据写 `prv:<request_id>`，上游产物写 `art:<id>#<version>`。

## 自检清单

- [ ] 标的、期间、单位三者齐全且一致
- [ ] 每条数值都能追到唯一 `request_id`
- [ ] 缺口与数据源 warnings 一一对应，无隐瞒
- [ ] 未出现评级、目标价、投资建议
- [ ] `posture` 与实际证据覆盖相符

## 参考材料

- `fact_registration`：事实登记与去重规则
- `gap_handling`：缺口分级与 posture 判定

## 方法加载入口

当前 Agent Harness 使用 `skill_search` 发现获准方法，再以返回的 name、fingerprint 调用 `skill_load`；读取参考资料时另传 reference。只加载本任务授权的版本。以上工具声明不授予权限，实际工具面与任务约束优先。

仍使用绑定技能接口的工作流任务若只提供 `load_skill`，按其实际 Schema 传 reference 读取当前包内资料；不要向该接口传入新接口参数，也不要假定可加载其他包。
