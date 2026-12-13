# 单 Agent 执行评测 · P0 离线验收与 P1 独立试评

对应[设计方案](../../docs/agent-execution-benchmark/design-v1.md)和[实施计划](../../docs/agent-execution-benchmark/implementation-plan.md)。当前交付包含可重复生成的测试数据、脚本回放、离线评分和真实执行链路探针。[P1 报告](../../docs/agent-execution-benchmark/p1-report.md)记录已完成的独立试评。待人工审核，未开放 P2。

## 数值精度

题库 `p0.synthetic.3` 和独立试评共用[业务精度规则](precision.py)。原始金额保持来源精度，股价与倍数保留两位小数，百分比保留两位小数，JSON 比率沿用小数表示。计算、筛选、排序均使用原值。离线复评在 metrics.json 中登记 precision 版本。已有试评目录保留冻结题面，更新后的题面只在新建题库或新实验中生效。

## 单位与结构化交付

- [冻结客户端](sources.py) 采用 `synthetic-cny.1`。数值回执增加 synthetic 标记及逐字段 units。金额为人民币元，股价为元/股，scale 为 1。直接调用、JS SDK 和回执复用都携带同一单位信息。标题检索不附加数值单位。既有错误币种和未覆盖量纲继续触发覆盖缺口。
- [交付契约](delivery.py) 版本 `rows.1`。独立试评在执行题的最后一轮将 Schema 传给 run_agent。题目列名与 Schema 由同一函数生成。模型通过 __harness_result 提交 rows，可选的 notes 单独进入 delivery_notes，导出至 evaluation/delivery_notes.jsonl。最终正文和 CSV 不含说明。H/I 语义题及 G 类首轮保留自然语言。
- 工具回执不得依赖题号推断单位。评分器不补字段、不修正数值、不提取混杂正文中的 JSON。报告加载时核对单位、Schema 与工具目录的哈希。旧试评按原目录指纹和评分规则回放。新旧实验不得续写到同一目录。旧预算专项复测入口绑定原始提示和契约，指纹改变后会拒绝执行。
- 离线脚本验证见 [test_execution_delivery.py](../../tests/integration/benchmark/test_execution_delivery.py)，[验收记录](../../docs/agent-execution-benchmark/delivery-validation.md) 单独列出真实模型验证缺口。

## 预算估算与离线回放

独立试评使用[评测账本](ledger.py)和[估算器](budget.py)。仅在官方 DeepSeek Flash、思考 enabled、强度 high、配置输出上限 4096 的组合下启用 `deepseek_flash_high_bytes_div3_v1`。其他组合保留后端原始上界。生产运行和旧 Harness 不经过这个入口。

1. 网关用完整请求上界检查上下文窗口。对官方适配器，该值为请求 JSON 的 UTF-8 字节数加 256。
2. 新估算器扣除已有的 256 后，对剩余字节数除以 3 向上取整，再加回 256。输出按本次请求上限全额预留。ProbeModel 和 SQL 账本按 attempt_id 共享一次报价。
3. 已知用量按实际值结算，含失败请求。即使实际消耗超出预留也会如实记录。未知用量继续冻结。该经验公式无法保证未来的单次请求绝不超额。
4. 每题 JSON 的 usage 记录上界、预估、输出预留和输入误差（预估减实际）。budget_events 记录被拒预留的维度、来源和额度缺口。metrics.json 的 budget_estimates 只汇总有估算记录的样本，历史数据没有逐次估算时请使用专用回放工具。

对旧版固定 4096 输出预留的独立 P1 账本，可运行以下离线命令。目标文件须为新文件。

```powershell
$env:PYTHONPATH = "src;."
$pilot = "output/execution-benchmark/pilot-9ca52/p1"
python -m benchmarks.execution.budget $pilot --out "$pilot/budget-replay-next.json"
```

工具先核对实验配置、题号、请求数、每笔结算与总量，再按旧预留反推请求上界。已启用新估算器的账本禁止重复换算。原来没有入账的拒绝请求无法通过该方法还原。

## 运行

在仓库根目录使用项目 Python 3.12 虚拟环境。输出目录应为空。以下示例在完成核验后自动清理生成的题库、轨迹和报告。

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from benchmarks.execution.cli import offline

with TemporaryDirectory() as folder:
    output = Path(folder)
    print(offline(output))
    print((output / "reports" / "summary.md").read_text(encoding="utf-8"))
```

若从 Python 直接导入，请先确保项目依赖已安装且 `src` 位于模块搜索路径。命令行入口 [measure_execution.py](../../scripts/measure/measure_execution.py) 自行配置路径。

| 命令 | 用途 |
|---|---|
| `python scripts/measure/measure_execution.py offline --out <空目录>` | 生成一次性合成数据及检查结果，正反例各 60 条，10 个故障条件。用完清理本次输出 |
| `python scripts/measure/measure_execution.py replay --history <live12目录> --out <新JSON文件>` | 只读对账 runs.jsonl 与 events.jsonl。缺失或总量不符时退出码为 2。旧记录缺少可观测信息的指标保持空值 |
| `python -m pytest tests/unit/benchmark -q -p no:cacheprovider` | 运行评测单元回归，不启动真实模型 |

CLI 不读取模型密钥或访问外部行情服务。历史对账只核对任务集合和计数，不能替代对每条执行证据的人工复核。输出文件请保存在隔离目录，不能作为正式基线导入。

## 可复查的证据

| 范围 | 入口及观察点 |
|---|---|
| 题库和真值 | [dataset.py](dataset.py) 生成 50 + 10 题，验证 12/48 分组、难度、引用和哈希。[reference.py](reference.py) 直接从合成数表独立求值。全部记录标记 synthetic。20 个 pending_real 仅占位，须核实真实需求后重新标注 |
| 数据源 | [sources.py](sources.py) 依据本地问财 MCP 目录注册 25 项。财务、行情、A 股筛选、新闻、公告、研报共 6 项提供受限合成响应，其余 19 项仅作目录候选。coverage.json 逐项列示。匹配器仅覆盖测试模板，不应按生产自然语言解析器使用 |
| 故障 | [faults.py](faults.py) 的状态在题内共享，按逻辑请求、标的和调用次数触发。[scenarios.py](scenarios.py) 只验证脚本正反例。J09、J10 在 CLI 中为事件标记，真实 JS 异常另见集成测试 |
| 评分与审核 | [scoring.py](scoring.py) 检查工具、业务参数、条件、数字、排序、CSV 和恢复分母。[review.py](review.py) 提供待审项裁剪、裁判校验、缓存键与人机校准计数。合成问答的语义标记仅用于校验评分控制流 |
| 执行与采集 | [runner.py](runner.py) 在隔离环境通过真实 run_agent、工具目录、ToolGateway、SQL 检查点、SourceService 的上游客户端接口和 Docker JS 执行单轮或多轮脚本。记录模型发出的工具意图、业务调用和沙箱事件。[traces.py](traces.py) 对标准化事件流去重及核对尝试次数 |
| 归因与比较 | [analysis.py](analysis.py) 生成脚本检查摘要、问题条目、检索和路由统计、配对修复与退化计数。人工已核验的正式成绩另行生成，不得把脚本检查项当作任务成功率 |

## 隔离集成检查

使用独占 Compose 项目和以 `_s1_test` 结尾的临时数据库。测试栈采用 [harness-test.yml](../../docker/harness-test.yml) 加 [benchmark-optimized.yml](../../docker/benchmark-optimized.yml)，需本地已准备 `fma-harness-test:local` 及 `fma-harness-js:benchmark-v6`。仅需 postgres、redis 与 sandbox-broker。禁止指向现有用户或生产数据库。设置 `FMA_TEST_RESULTS` 为本轮独立空目录，容器内设置 `FMA_BENCH_INTEGRATION=1` 和 `PYTHONPATH=/app/src:/app/tests:/app`。

隔离测试包含以下文件及 test_ptc_parallel_limit.py。每次测试使用临时 test 容器并在退出时删除。无论成功与否，最后仅针对本次独占项目执行 Compose down 并移除其卷，核查容器、网络、临时目录及沙箱均已清理。

- [test_execution_p0.py](../../tests/integration/benchmark/test_execution_p0.py) 验证工具搜索与加载、Direct、JS 类型错误后重新执行、八标的数据回执跨程序复用。
- [test_execution_faults.py](../../tests/integration/benchmark/test_execution_faults.py) 验证 J02 模型可见超时与 J08 仅补取两个缺失标的。
- [test_benchmark_paths.py](../../tests/integration/benchmark/test_benchmark_paths.py) 回归旧 Harness 的 SDK、异常、计量和清理路径。

- [test_execution_pilot.py](../../tests/integration/benchmark/test_execution_pilot.py) 验证多轮历史、隔离 CSV、工作区越权、J01 超时与 J10 程序交付注入恢复。

## 独立 P1 与复核

[独立试题](pilot.py)固定 12 个题号，使用独立合成来源。真实运行入口 [campaign.py](campaign.py) 只允许专用隔离环境，显式参数为 `--run-independent-p1`，凭据通过标准输入传入。每题开始先独占创建 .started，已开始任务不自动重试。仅有开始标记且无记录时需人工排查。保留试评原始文件和标记，禁止从新目录重复启动以规避限制。

[语义审核](../../scripts/measure/review_execution.py) 需单独显式指定 `--run-judge`，只处理 H01 和 I01。原始判断按证据哈希存储。模型不可用或结果无法校验时留给人工复核。请勿重复付费运行来生成报告。

在清理独立数据库之前，将专用库中按创建时间排序的 token 预留和结算清单导出为 budget-audit.json。每题一行对象，组成 JSON 数组。保留 case_id、cap、pending、tokens 及按时间排序的 requests 数组，内含 reserved、settled、status。本次账本已保留，离线重评不需要启动数据库。

```powershell
$pilot = "output/execution-benchmark/pilot-9ca52/p1"
python scripts/measure/report_execution.py $pilot --out "$pilot/review-next"
```

输出目录必须尚不存在。可追加 `--human 已审核.json`，输入为题号到 pass、fail 或 uncertain 的 JSON 对象，缺失项保留待审。H01、I01 的独立语义判定可补齐未决项。硬规则冲突保留原判并标记 review_required。人工记录文件为空表示尚无人审。报告包含独立的原始规则、Judge、人工记录、初评、事件及异常项。保留 review-v1，不覆盖既有结论。

2026-12-12 验收为 130 项单元、28 项隔离集成通过。60 个脚本正例和 60 个反例均符合预期，10 种预设事件触发。原 live12 账本缺失，20 个真实来源名额保持待核验。合成处理器不覆盖完整生产缓存与证据持久化。P1 不计入正式基线，未启动 P2。
