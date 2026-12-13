---
name: financial_modeling
description: 投行级财务建模与估值分析：三表联动、DCF、可比公司、LBO、并购、先例交易六大基础模型，及 APV/SOTP/DDM/实物期权等高阶方法与行业适配层，按需路由加载
version: 1.3.2
allowed-tools:
  - skill_search
  - skill_load
  - read
  - write
  - edit
  - bash
---

# 财务建模与估值分析（financial_modeling）

按任务需要加载参考资料，无固定阅读顺序或全文读取门槛。事实和口径缺口在回复中明确说明，不编造数字、引用或完成状态。

## 本期执行边界（重要）

解读已有模型时，使用参考资料核对估值日、可比样本与敏感假设，并引用已有结果。通过常驻 bash 进行职责范围内的计算；任务明确禁止代码执行时，将所需输入及模型假设交回主 Agent。

- **计算脚本走 `bash`**：使用 `python script.py` 或 heredoc 执行。镜像预装本版本标准脚本，脚本与依赖随镜像固定；沙箱禁网、只读根、非 root，不在线安装依赖。
- 计算过程仍需可复核：假设总表 → 计算过程 → 核心结论（BLUF）→ 敏感性 → 风险/局限；本期不交付 Excel 文件。
- 数据获取一律使用本会话数据工具（见下方数据路由），不要虚构行情、财务或估值数字。

## 脚本用法

标准计算脚本通过环境变量 `FM_SKILLS_DIR` 暴露（容器内为 `/opt/fma/skills`）；可在 bash 中调用 Python：

```python
import os, sys, json
from pathlib import Path
sys.path.insert(0, os.path.join(os.environ["FM_SKILLS_DIR"], "financial_modeling", "scripts"))
from growth import ...          # 同比/环比/CAGR/累计转单季
from ratios import ...          # 毛利率、净利率、ROE、负债率
from dcf import fcff_dcf        # 显式 FCFF 年末折现
from sensitivity import ...     # WACC × 永续增长率矩阵
from valuation import ...       # PE/PB/PS/EV-EBITDA

out = Path(os.environ["RC_OUTPUT_DIR"])   # 当前工作区目录
(out / "result.json").write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
```

- 工作区文件在调用之间保留；技能目录和 `/input` 冻结材料只读，Shell 变量与后台进程不保留。
- 单次默认 120 秒、最多 300 秒；长计算须拆分或缩小范围，明确检查 timed_out 与 exit_code。
- 金融计算输出使用有限十进制字符串，禁止 NaN/Infinity；可以写 `result.json` 便于复核（契约见 `skill_load(name="financial_modeling", fingerprint="<当前指纹>", reference="execution-contract")`）。普通 Shell 命令不强制此文件。
- `charts.py` 的 ECharts 分支依赖容器内 `/opt/renderer`（未内置时改用 matplotlib）。

## 数据路由

### 多公司净利润同比

使用镜像内标准程序 `/opt/fma/calculations/profit_comparison.py`，不另建计算工具。默认合并报表归母净利润；用户指定净利润或扣非归母时，分别使用 `net_profit` 或 `parent_net_profit_excl_nonrecurring`。必须明确公司代码及市场、两期期间和期间类型，不猜测“最新年报”。

1. 并行调用获准的 `iwencai::query_finance_data`，检查每个查询的状态并保留 `provenance_id`。PTC 使用 JavaScript 编排，计算仍由普通 `bash` 完成。
2. 用 `write` 保存请求文件，仅引用已冻结数据，不抄写金额。例如 `{"current_period":"2025","base_period":"2024","window":"annual","companies":[{"entity":"600519.SH","input_refs":["<实际来源引用>"]},{"entity":"000858.SZ","input_refs":["<实际来源引用>"]}]}`。季度使用 `YYYYQn`，`window` 明确选择 `cumulative` 或 `single_quarter`。
3. 调用 `bash`，`input_refs` 包含上述全部引用，命令为 `python /opt/fma/calculations/profit_comparison.py request.json /input/materials.json profit-comparison.json`。随后用 `read` 检查结果；检查 Bash 的 exit_code 和 timed_out，也检查 JSON 的 status，进程成功不代表获得可比数据。
4. 来源字段必须证明指标、期间、金额单位、币种、合并范围和会计口径。查询文字不能补充来源缺失的元数据。重复冲突、版本不一致、缺数、零或负基期均明确排除，不补零、不强行计算同比。`partial` 仅报告有效项和排除原因；`unavailable` 不给出数字结论。仅两家及以上同口径有效结果可排名。
5. 输出保留字段映射、原始值及单位、JSON pointer、来源引用和校验结果。不得通过手工补写元数据将未核验查询结果变成已验证事实。

需要行情、财务或估值数据时：

1. 通过当前工具面或 `tool_search` 自动加载授权工具并取得参数 Schema；以下为注册表名称，函数调用使用实际暴露的名称，不自行拼接或假定参数。
2. 标的消歧使用 `iwencai::query_basicinfo_data`，核对代码、交易市场和资产类型，不假设代码长度；同名多标的时先明确对象。
3. 行情使用 `iwencai::query_market_data`，财务使用 `iwencai::query_finance_data`，行业及行业估值对照使用 `iwencai::query_industry_data`。财报核验可使用获准的 `iwencai::search_announcements`。明确查询时点、报告期、币种、单位和会计口径。
4. 历史行情没有已确认的完全等价入口。查询后逐项核验区间、频率、复权方式和序列完整性；无法满足则记录缺口，不得以实时行情替代历史序列。市场估值指标须核对返回口径；DCF 等模型估值由已核验输入通过 bash 执行标准脚本计算。
5. 单次业务查询使用统一 function calling；批量编排仅在当前角色及任务已获授权时使用 `execute_code`，其中编写 JavaScript 调用获准工具。Python 计算走 `bash`。Bash 不联网、不持有数据源凭证；通过 input_refs 传入已取得的材料，在 `/input/materials.json` 查询只读文件路径。
6. 按实际结果契约检查状态、错误及缺口，保留 provenance_id、evidence_ids 和 result_artifact_ref 等实际返回的引用；preview_head / preview_tail 只是预览，内容不足时通过获准读取入口读取完整产物。不假定所有响应都有同一组顶层字段，也不把空结果视作零值。用户数据仍标注 `[INPUT]` 并核验单位、期间与口径。

| 分析目的 | 参考材料 |
|---|---|
| 同比、环比、CAGR、累计转单季、百分点 | `scripts/growth.py` |
| 毛利率、净利率、ROE、ROA、负债率 | `scripts/ratios.py` |
| 毛利率环比归因、业务结构与原材料价格贡献 | `skill_load(name="financial_modeling", fingerprint="<当前指纹>", reference="gross-margin-attribution")` |
| PE、PB、PS、EV/EBITDA | `scripts/valuation.py` |
| 可比公司表 | `scripts/comparison.py` |
| 显式 FCFF 的年末折现 DCF | `skill_load(name="financial_modeling", fingerprint="<当前指纹>", reference="dcf-model")` + `scripts/dcf.py` |
| WACC × 永续增长率 | `scripts/sensitivity.py` |
| 输入、十进制与结果清单 | `skill_load(name="financial_modeling", fingerprint="<当前指纹>", reference="execution-contract")` |
| 图种与展示选择 | `skill_load(name="financial_modeling", fingerprint="<当前指纹>", reference="chart-selection")` |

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

## 方法加载入口

当前 Agent Harness 使用 `skill_search` 发现获准方法，再以返回的 name、fingerprint 调用 `skill_load`；读取参考资料时另传 reference。只加载本任务授权的版本。以上工具声明不授予权限，实际工具面与任务约束优先。

仍使用绑定技能接口的工作流任务若只提供 `load_skill`，按其实际 Schema 传 reference 读取当前包内资料；不要向该接口传入新接口参数，也不要假定可加载其他包。
