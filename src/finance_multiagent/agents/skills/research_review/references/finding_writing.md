# Finding 写作规范与严重度分级

## 必备字段

| 字段 | 要求 |
|---|---|
| `finding_id` | 稳定标识，形如 `rv_1` |
| `aspect` | `fact` / `logic` / `model` |
| `target_task_key` | 指向产生该内容的任务，已知则填 |
| `target_port` | 指向端口，已知则填 |
| `target_section` | 指向章节，已知则填 |
| `severity` | `low` / `medium` / `high` / `critical` |
| `suggested_action` | 可执行的具体修改动作 |
| `reason` | 问题为什么成立，必须有证据依据 |
| `evidence_refs` | 非空，只能引用材料中存在的标识 |

`target_task_key` / `target_port` / `target_section` 至少填写一项，确保问题可定位。

## 严重度分级

| 级别 | 定义 | 示例 |
|---|---|---|
| critical | 结论不可用，或引用造假 | 引用编号不存在；估值结论无模型依据 |
| high | 结论可能错误，需修订后重审 | 关键数字无来源；同比环比混用导致方向错误 |
| medium | 表述不严谨但不改变结论 | 标注类型不准确；口径说明缺失 |
| low | 可读性或完整性问题 | 章节内重复表述；单位格式不统一 |

## 写作要求

### 应做

- 一条 finding 只描述一个问题，指明位置与修改动作。
- `reason` 说明「哪一段、哪个数字、与哪条证据冲突」。
- `suggested_action` 使用动作动词：补充、替换、删除、明确、复算。

### 不应做

- 不写「建议加强分析」这类无法执行的意见。
- 不把写作风格偏好记为 finding。
- 不重复记录同一根因的多个表现（合并为一条并列举位置）。
- 不在 finding 中直接给出替代结论（审核不代写）。

## 示例

```json
{
  "finding_id": "rv_2",
  "aspect": "model",
  "target_task_key": "fin_analyze",
  "target_port": "analysis",
  "target_section": "financials",
  "severity": "high",
  "suggested_action": "改用单季口径复算毛利率，并注明转换方法",
  "reason": "草稿用累计毛利率与上期单季毛利率比较，口径不一致导致变动方向可能失真",
  "evidence_refs": ["fact_gross_margin_2025q3", "fact_gross_margin_2024q3"]
}
```

## 提交前检查

- [ ] 每条 finding 的 `evidence_refs` 均来自材料
- [ ] 严重度与问题影响匹配
- [ ] 无重复登记
- [ ] `status` 与最高严重度一致
