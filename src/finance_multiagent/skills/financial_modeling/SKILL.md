---
name: financial_modeling
description: 投行级财务建模与估值分析：三表联动、DCF、可比公司、LBO、并购、先例交易六大基础模型，及 APV/SOTP/DDM/实物期权等高阶方法与行业适配层，按需路由加载
version: 1.1.3
allowed-tools:
  - load_skill
  - py_exec
---

# 财务建模与估值分析（financial_modeling）

按任务需要加载参考资料，无固定阅读顺序或全文读取门槛。事实和口径缺口在回复中明确说明，不编造数字、引用或完成状态。

## 本期执行边界（重要）

解读已有模型时，使用参考资料核对估值日、可比样本与敏感假设，并引用已有结果。重新计算需要任务明确授予计算工具；缺少授权时，将所需输入及模型假设交回主 Agent。

- **计算脚本走 `py_exec`**：沙箱已接入，`scripts/` 下的标准脚本可直接调用（见下方「脚本用法」）。沙箱禁网、只读根、非 root，禁止 `pip install` 与网络访问。
- 计算过程仍需可复核：假设总表 → 计算过程 → 核心结论（BLUF）→ 敏感性 → 风险/局限；本期不交付 Excel 文件。
- 数据获取一律使用本会话数据工具（见下方数据路由），不要虚构行情、财务或估值数字。

## 脚本用法

技能目录在沙箱内通过环境变量 `FM_SKILLS_DIR` 暴露（容器内为 `/mnt/tools`）：

```python
import os, sys, json
from pathlib import Path
sys.path.insert(0, os.path.join(os.environ["FM_SKILLS_DIR"], "financial_modeling", "scripts"))
from growth import ...          # 同比/环比/CAGR/累计转单季
from ratios import ...          # 毛利率、净利率、ROE、负债率
from dcf import fcff_dcf        # 显式 FCFF 年末折现
from sensitivity import ...     # WACC × 永续增长率矩阵
from valuation import ...       # PE/PB/PS/EV-EBITDA

out = Path(os.environ["RC_OUTPUT_DIR"])   # 唯一可写产物目录
(out / "result.json").write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
```

- 只有 `RC_OUTPUT_DIR` 可写；`/workspace/tasks` 与技能目录是只读快照。
- 单次执行 ≤120s；长计算须拆分或缩小范围，超时返回 `sandbox_timeout`。
- 输出必须为有限十进制字符串，禁止 NaN/Infinity；结果写 `result.json`（契约见 `load_skill(reference="execution-contract")`）。
- `charts.py` 的 ECharts 分支依赖容器内 `/opt/renderer`（未内置时改用 matplotlib）。

## 数据路由

需要行情、财务或估值数据时：

1. 标的名称不确定时先用 `meta.search` / `search_symbols` 解析六位代码；
2. 需要单一标的截面时，分别调用已启用的 `data.get_quote` / `data.get_history` / `data.get_financials` / `data.get_valuation`（以及用户 MCP 的对应工具），以 envelope `items` 作为建模输入，以 `warnings` 作为缺口；新闻端点不可用则显式标注，不编造；
3. 在 `py_exec` 内批量取数用只读模块（PTC）：
   ```python
   import finance_multiagent_data as data
   rows = data.history("600519.SH", "2025-01-01", "2025-12-31")
   ```
   可用方法：`quote / history / financials / valuation / news / search_symbols`，返回 dict 列表；溯源由宿主网关自动写入。
4. 工具返回 `error_code` 或 warnings 时明确说明数据缺口；用户直接提供的数据仍需标注 `[INPUT]` 并核验单位、期间与口径。

| 分析目的 | 参考材料 |
|---|---|
| 同比、环比、CAGR、累计转单季、百分点 | `scripts/growth.py` |
| 毛利率、净利率、ROE、ROA、负债率 | `scripts/ratios.py` |
| 毛利率环比归因、业务结构与原材料价格贡献 | `load_skill(reference="gross-margin-attribution")` |
| PE、PB、PS、EV/EBITDA | `scripts/valuation.py` |
| 可比公司表 | `scripts/comparison.py` |
| 显式 FCFF 的年末折现 DCF | `load_skill(reference="dcf-model")` + `scripts/dcf.py` |
| WACC × 永续增长率 | `scripts/sensitivity.py` |
| 输入、十进制与结果清单 | `load_skill(reference="execution-contract")` |
| 图种与展示选择 | `load_skill(reference="chart-selection")` |

## 触发条件

| 关键词 | 路由 |
|---|---|
| 三表联动、财务预测、利润表预测、资产负债表、现金流量表 | three-statement |
| DCF、折现现金流、内在价值、WACC、终值、每股价值 | dcf |
| 可比公司、Trading Comps、PE倍数、EV/EBITDA、相对估值 | comps |
| LBO、杠杆收购、IRR、MOIC、Cash Sweep | lbo |
| 并购、M&A、增厚稀释、协同效应、EPS影响 | merger |
| 先例交易、控制权溢价、历史交易倍数 | precedent |
| APV、SOTP、分部估值、DDM、剩余收益、实物期权 | advanced |
| SaaS估值、银行估值、REIT、NAV、管线估值、储量估值 | industry |
| 综合估值、全套建模、完整估值报告 | full（加载全部） |

## 路由判定与按需加载

| 信号 | 路由 |
|---|---|
| 用户明确指定模型类型 | 只加载对应 reference |
| 用户要求「估值」且无具体方法 | dcf + comps |
| 用户要求「全套估值」或「投行级分析」 | 全部 reference |
| 涉及收购/并购交易 | merger + precedent |
| 涉及 PE/基金/杠杆收购 | lbo（可追加 three-statement） |
| 财务预测但不涉及估值 | three-statement |
| 特定行业（SaaS/银行/REIT/油气/生物科技） | industry + 对应基础模型 |

| 路由 | 必须加载 | 可选加载 |
|---|---|---|
| three-statement | `three-statement-model` | — |
| dcf | `dcf-model` | `three-statement-model`（从头建模时） |
| comps | `comps-analysis` | — |
| lbo | `lbo-model` | `three-statement-model`（运营模型部分） |
| merger | `merger-model` | `comps-analysis`（支付方式判断） |
| precedent | `precedent-transactions` | `comps-analysis`（对比分析） |
| advanced | `advanced-techniques` | 对应基础模型 reference |
| industry | `industry-overlays` | 对应基础模型 reference |

## 核心执行纪律

### 数据标注（强制）

| 标签 | 含义 |
|---|---|
| `[INPUT]` | 用户提供或分析师假设的输入值 |
| `[CALC]` | 由公式计算得出 |
| `[MKT]` | 市场公开数据（需标注来源和日期） |
| `[EST]` | 分析师估计值（需说明估计逻辑） |

### 建模规范

1. **假设集中**：所有可调参数集中在假设表，正文计算中不出现硬编码数字；
2. **单位一致**：全模型统一货币单位（$M 或 ¥亿），开头声明；
3. **时间轴对齐**：所有表格列对应相同财年/季度；
4. **勾稽检查**：三表模型必须验证 BS 平衡（资产=负债+权益），CF 期末现金=BS 现金；
5. **情景区分**：涉及预测时，默认提供 Base Case；用户要求时追加 Bull/Bear。

### 分步验证要点

完整建模在以下节点向用户确认，防止假设错误传导：数据确认（原始输入）→ 收入逻辑（预测方法与 CAGR）→ WACC（组件算完再进终值）→ 交易结构（Sources & Uses）→ 估值结论（关键假设摘要）。无法确认时把未确认输入记为假设或限制。

## 模型审计 Checklist（输出前必检）

无法核验的 FAIL 项明确写入局限性，不伪造计算结果或修改证据。

| # | 检查项 | 标准 |
|---|---|---|
| 1 | 单位一致 | 全模型同一货币单位，开头已声明 |
| 2 | 假设集中 | 正文无硬编码数字，所有假设可追溯至假设表 |
| 3 | 时间轴对齐 | 所有表格列对应同一财年 |
| 4 | 数据标注 | 每个数字有 [INPUT]/[CALC]/[MKT]/[EST] 标签 |
| 5 | 数值合理性 | 毛利率 0-100%，增长率不极端，WACC 5-15% |
| 6 | BS 平衡（三表） | 资产 - 负债 - 权益 = 0 |
| 7 | CF 现金 tie-out（三表） | CF 期末现金 = BS Cash |
| 8 | g < WACC（DCF） | 永续增长率严格小于折现率 |
| 9 | TV 占比（DCF） | 60-80% 正常；80-90% 标注观察；>90% 需警示 |
| 10 | S&U 平衡（LBO/M&A） | Sources = Uses 精确匹配 |
| 11 | EPS 时间维度（M&A） | Year 1/2/3 分别计算，体现协同渐进 |

## 不负责

实时行情获取/交易执行、技术面分析/K线形态、宏观经济预测、法律/税务咨询、会计准则解读（仅按通用 GAAP/IFRS 建模）。
