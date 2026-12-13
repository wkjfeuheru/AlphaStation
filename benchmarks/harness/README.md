# Agent Harness 对照评测

入口：`python scripts/measure/measure_harness.py {prepare,run,report}`。本目录是独立评测实现，不修改生产工具授权目录或生产数据库结构。2026-12-10 优化同步改善了共享工具搜索、JS SDK 和沙箱诊断；评测策略不改变产品默认模型预算。

## 评测口径

- 默认 `run --repeats 1`，六类多标的任务各执行一次 Direct 和一次 PTC，共 12 次。执行顺序使用固定种子 `20261210`，两种模式各先执行 3 对。
- 复现历史的 36 次方案可显式指定 `--repeats 3`。报告从实验账本读取已冻结的任务清单。一次任务可能包含多次模型请求，失败和重试均计入原任务。
- 两组走同一个 `application.runtime.run_agent` 和原生 `AgentEngine`，使用相同模型、业务工具 schema 和冻结数据。关闭 planning、delegate、skills、memory。
- Direct 保留项目当前顺序执行工具的行为；PTC 使用原 Docker JavaScript 沙箱、`programs.drive` 和共享 ToolGateway，最多 10 路并发。评测适配器只开放 `snapshot_read`、`calculate`，不改变产品金融工具白名单。
- 结果反映模型交互、工具执行组织方式、SQL/checkpoint 和沙箱开销。冻结数据本地读取，因此不能当作实时数据源网络延迟或完整多 Agent 系统评测。
- 模型适配器实际发送 `temperature=0`，未设置模型 seed。单轮配对结果只描述当次表现，无法估计同一任务多次运行的波动。

| 任务 | 标的数 | 内容 |
|---|---:|---|
| T1 | 3 | 2024/2025 营收同比、2023–2025 CAGR、排序 |
| T2 | 5 | 2025 净利率、负债率、阈值筛选 |
| T3 | 8 | 先筛选正营收增长，再读取现金流/利润，检查条件执行过程 |
| T4 | 8 | 静态 PE、中位数、低于中位数筛选 |
| T5 | 8 | 利润 ±10% 情景 PE 与排序变化 |
| T6 | 8 | 60 个交易日的收益、最大回撤、年化样本波动率 |

标的固定为 `600519.SH,000858.SZ,000568.SZ,600809.SH,002304.SZ,000596.SZ,603369.SH,600779.SH`。年度财务口径为 2023/2024/2025 年报；行情截止 2026-12-09；金额人民币元；价格必须明确为前复权，8 个标的共用有序的 60 个交易日。

用户随后授权“先用已有的数据跑完评测”。本次另建 `available-40` 实验：快照显式声明 `price_days: 40`，T6 同步采用 40 个价格、39 个日收益率，任务期标签、工具说明和报告均标注 40 日。T1–T5、36 次执行计划、模型和其他上限保持一致。原始 60 日协议仍是默认值，原始缺口及失败采集回执保留。

成功条件：完整结构化答案、正确数值/排序/筛选、实际读取的必要来源引用、正确的执行方法。独立 Decimal 标准答案不提供给模型；运行工具使用另一套 float 实现。误差上限 `max(1e-6, abs(expected)*1e-4)`；证券顺序、日期、缺失原因严格匹配。无效分母必须返回 null，不能编造数据。

## 隔离环境

以下命令在仓库根目录的 PowerShell 执行。数据库名称和用户有运行时校验；Compose 不发布数据库端口。基础镜像构建见 `docker/HARNESS_TESTS.md`。

```powershell
$env:FMA_TEST_DB='harness_bench_20261210_s1_test'
$env:FMA_TEST_RESULTS='../output/harness-benchmark-20261210'
$compose=@('--env-file','.env','-p','fma-benchmark-20261210','-f','docker/harness-test.yml','-f','docker/benchmark.yml')
docker compose @compose up -d postgres redis minio qdrant sandbox-broker
docker compose @compose run --rm init
```

`docker/benchmark.yml` 使用离线模型配置，适用于测试和数据准备。真实模型调用必须额外显式加载 `docker/benchmark-live.yml`，将 `.env` 的 `FMA_MODEL_URL/KEY/STANDARD` 映射给执行容器。不要输出 `docker compose config` 的完整环境配置，以免暴露凭证。

## 捕获与冻结数据

```powershell
python scripts/measure/measure_harness.py prepare --requests-template --output output/harness-benchmark-20261210/data
docker compose @compose --profile capture up -d --build benchmark-source
docker compose @compose run --rm --no-deps test python scripts/measure/measure_harness.py prepare --requests /results/data/capture-requests.json --output /results/data
```

默认请求只是采集模板，不保证上游自然语言解析完整。失败会保存 `capture_failure.json`；已完成响应带请求及内容 SHA-256，不重复请求。更改请求必须使用新采集目录，不能覆盖历史回执。

采集成功只代表获得原始响应。仍需逐列核对证券代码、年报期、单位、交易日期和复权口径，然后提供明确 `bindings.json`；不能把未复权收盘价或只返回最近一天的数据充作 60 日前复权序列。

`bindings.json` 包含 `records` 的完整形状和 `bindings` 映射。每个标的形状如下（所有叶子必须有来源绑定，null 仅为形状占位）：

```json
{
  "records": {
    "600519.SH": {
      "financials": {
        "2023": {"revenue": null, "net_profit": null, "operating_cashflow": null, "assets": null, "liabilities": null},
        "2024": {"revenue": null, "net_profit": null, "operating_cashflow": null, "assets": null, "liabilities": null},
        "2025": {"revenue": null, "net_profit": null, "operating_cashflow": null, "assets": null, "liabilities": null}
      },
      "market": {"date": null, "close": null, "market_cap": null},
      "prices": [{"date": null, "close": null}],
      "source_refs": ["raw:annual-2023", "raw:annual-2024", "raw:annual-2025", "raw:market", "raw:prices"]
    }
  },
  "bindings": {
    "/records/600519.SH/financials/2025/revenue": {
      "source": "raw:annual-2025", "pointer": "/datas/0/营业收入[20251231]", "numeric": true, "scale": "1"
    },
    "/records/600519.SH/market/date": {
      "source": "raw:market", "pointer": "/columns/4/timestamp", "date_format": "%Y%m%d"
    }
  }
}
```

这是格式示例，行号/字段名不是预设真实映射。扩展到全部 8 个标的、60 日序列及全部叶子。JSON pointer 的 `/`、`~` 分别编码为 `~1`、`~0`；日期支持 `%Y%m%d` 和 `%Y-%m-%d`。金额 `scale` 必须由原始单位确定。

```powershell
docker compose @compose run --rm --no-deps test python scripts/measure/measure_harness.py prepare --bindings /results/data/bindings.json --output /results/data
```

这会生成 `data/frozen/{snapshot,tasks,answers,manifest}.json`，冻结后拒绝覆盖；加载时验证哈希、绑定、任务定义及重新计算的标准答案。也可用 `prepare --input normalized-snapshot.json --output frozen-dir` 导入已规范化且保留完整原始回执/绑定的真实数据包。

## 执行与恢复

按本次用户要求，不设置人民币预算，且未提供计费单价：

```powershell
docker compose @compose -f docker/benchmark-live.yml run --rm --no-deps test python scripts/measure/measure_harness.py run --dataset /results/data/frozen --output /results/experiment --no-cost-budget
```

`cost_cny=null` 表示未知，不是免费。Token 从供应商实际 usage 记录；无价格模式仍使用原 SQL Token 预留/结算及 checkpoint 权限检查，但不写虚假的零价 CostLedger。独立数据库中的未启用 cost 预算槽位为 0，不作为实际费用证据。

如果日后需要计费上限，提供 `--prices` 文件（`model,input_cny_per_mtok,output_cny_per_mtok,source,verified_by,verified_at`，时间必须有时区），并省略 `--no-cost-budget`；默认上限 30 元。不得填写猜测价格。计费采用固定输入/输出单价；缓存、阶梯价格需另行核对，不能据此声称账单级精确金额。

每次任务最多 40 次实际模型调用、累计 120000 Token、60 次业务工具调用、600 秒；单次输出最多 4096 Token，单个 JS 程序最多 120 秒。SDK 隐式重试关闭；优化版由共享 ModelGateway 对流输出开始前的暂时性故障最多尝试 3 次，失败尝试全部计入。未知 usage 保持未知且完整保留 Token 预留上界；有人民币预算时未知 usage 仍停止。外层 SQL 工具预算 200 包含工具搜索/加载/执行控制调用。

相同命令可恢复：配置、代码、镜像、数据集及模型端点哈希必须一致。已结束任务（包括失败）不会自动重跑或覆盖。SQLite journal 在发请求前持久化预留；未知用量不能默认为零。有人民币预算时，未知用量阻止后续请求，须据供应商证据核对。显式无人民币预算时，只有已分类的流开始前暂时性模型故障允许任务内有限重试；未知用量的完整预留继续占用 120000 Token 上限，成功后也不释放或计零。进程锁阻止同一实验同时执行多个 runner。

## 优化版同数据复测

复用 `available-40/frozen` 原目录，不重新采集或重新生成题目/标准答案。使用新输出目录和独立 Compose 项目。通过现有 `output_schema` 提交结果，两组均直接加载已知的两个业务工具；PTC 使用 `tools.mapLimit`、明确入口和单程序处理提示。只在模型输入中替换较早已完成的长程序代码为哈希占位，完整代码与工具结果仍在原始执行记录中。数值容差、行排序、证据和条件读取评分均不变。

```powershell
docker build -t fma-harness-js:benchmark-v2 -f docker/sandbox-js/Dockerfile docker/sandbox-js
$env:FMA_TEST_DB='harness_bench_opt_20261210_s1_test'
$env:FMA_TEST_RESULTS='../output/harness-benchmark-20261210'
$compose=@('--env-file','.env','-p','fma-benchmark-opt-20261210','-f','docker/harness-test.yml','-f','docker/benchmark.yml','-f','docker/benchmark-optimized.yml')
docker compose @compose up -d postgres redis minio qdrant sandbox-broker
docker compose @compose run --rm init
docker compose @compose -f docker/benchmark-live.yml run --rm --no-deps test python scripts/measure/measure_harness.py run --dataset /results/available-40/frozen --output /results/available-40/optimized-v3 --no-cost-budget
```

本轮验证组合优化的实际效果，不把前后差值归因于某个单独改动。暂不放宽 4096 输出上限、不改保守字节预留、不启用跨程序数据缓存：先根据新记录判断是否还需要额外消融实验。

`optimized-v2` 已保留 36 次 HTTP 403 记录；独立无工具最小请求确认供应商 `insufficient_quota`（免费额度已耗尽）。没有执行到业务工具，usage 全部未知，不能作为优化性能结果。账户恢复后使用新目录 `optimized-v3`。已补充 HTTP 401/403、400/404/422 的整批停止策略，不覆盖 v2 的失败证据。

## 报告与验证

```powershell
python scripts/measure/measure_harness.py report --output output/harness-benchmark-20261210/experiment
python -m pytest tests/unit/benchmark tests/unit/harness tests/contracts tests/architecture -q
docker compose @compose run --rm --no-deps test python -m pytest tests/integration/benchmark tests/integration/harness/test_budget_transactions.py tests/integration/harness/test_harness_child_budget.py -q
```

报告输出 `runs.jsonl`、`events.jsonl`、`runs.csv`、`summary.json` 和 `report.md`。逐次记录模型 usage、端到端耗时、答案、工具来源、程序、失败分类；不包含 API 密钥。报告保留失败和未知用量，单列双方成功配对的绝对 Token/毫秒差值，负数照实输出。不用挑选最好的一次或预设提升幅度。

`elapsed_ms` 从单次应用运行开始到完成或失败，包括模型、工具、SQL 和沙箱执行，不是首 Token 延迟；不包括数据采集、数据集规范化、准备测试用户以及终止后的清理等待。

集成测试使用脚本模型和合成快照，但真实运行 SQL、ToolGateway、checkpoint 和 Docker；它们只验证工程路径，不能作为性能数字。真实运行 CLI 拒绝 `synthetic_test_only` 数据集。

结束后仅停止这个隔离项目，保留证据和数据卷：

```powershell
docker compose @compose --profile capture stop
```

### PTC 依赖感知并发（2026-12-11）

当前 SDK、runner、Broker 和宿主执行上限统一为每个程序 10 个在途调用。输入已就绪且互不依赖的取数与计算均使用有界并发；依赖链、条件取数和冲突写入仍保持必要顺序，禁止嵌套并发突破程序总上限。使用 `fma-harness-js:benchmark-v3` 镜像，新实验冻结 `ptc_max_inflight=10`；历史无此字段的实验仍按 4 路报告。并发上限不等于每个任务都会达到该并发，需检查实际执行轨迹。
