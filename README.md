# Finance-MultiAgent

AlphaStation 本地金融投研工作台。用户在工作区发起研究，主 Agent 根据任务选择 Direct、Planning、PTC 或 Hybrid，交付时可复核引用、计算依据、审核结果与用途确认。开发顺序和各阶段验收依据见[实施计划](docs/07.实施计划.md)，页面见[交互原型](docs/prototype/index.html)，投研技能包位于 [skills](src/finance_multiagent/skills/)。

## 本机启动

准备 Docker Engine（Linux 容器）、Docker Compose v2 或以上。首次构建需要访问镜像仓库、PyPI 和 npm registry。

必须在**本仓库根目录**执行（该目录同时包含 `docker-compose.yml` 和 `scripts/ops/configure.py`）。若终端停在外层同名父目录，先进入内层：

```powershell
cd Finance-MultiAgent
python scripts/ops/configure.py
docker compose up -d --build
```

在父目录执行会报找不到 `scripts/ops/configure.py`，以及 `no configuration file provided: not found`。进入正确目录后可用 `dir docker-compose.yml`（PowerShell）或 `ls docker-compose.yml` 确认。

`configure.py` 使用 Python 3 标准库生成本地 `.env` 和随机存储凭据，可重复执行。也可按 `.env.example` 手工配置。之后只需 `docker compose up -d` 即可部署。默认工作台地址为 **http://127.0.0.1:8180**，通过 `FMA_WEB_PORT` 可调整端口。PostgreSQL、Redis、MinIO 和 API 仅在 Compose 网络内可达。

`init` 运行 Alembic 迁移并初始化版本化存储桶，`sandbox-check` 验证非 root 沙箱。这两个服务完成后显示 Exited (0)。常驻 `scheduler` 负责定时任务触发，`job-worker` 执行作业和排队的会话。可用 `docker compose up -d --scale job-worker=2` 扩容，应用运行日志按 UTC 日期保存在 `research-logs` 卷中，例如 `docker compose exec scheduler ls /var/log/research`。任务配置、通知及运行中插话见[需求说明书 §8](docs/01.需求规格说明书.md#8-p1-定时任务会话排队与后续规划)及[架构设计 §6.1](docs/02.技术与架构设计.md#61-p1-定时任务与多副本部署)。

- `GET /healthz` 返回进程版本和运行时长。
- `GET /readyz` 检查数据库迁移、Redis、MinIO 存储桶、行情 MCP、知识 MCP 和模型。依赖全部可用时为 ok；部分不可用或未配置时为 degraded；六项均不可用时返回 HTTP 503。
- `.env` 可配置云端 OpenAI-compatible 基础 URL、部署的三档模型 ID 与服务端 Key。探针通过模型列表校验配置。MCP 填容器可达的 Streamable HTTP 端点，探针执行 initialize 握手。Docker Desktop 访问宿主机服务可使用 `host.docker.internal`。实际研究还需要有效的模型调用配置、研究预算和相应来源的使用授权。
- 日常停止用 `docker compose stop`；启动用 `docker compose up -d`。容器重建时同一项目名复用数据库、Redis、对象存储和工作区命名卷；`down -v` 会删除这些数据。

## 发起第一项研究前

1. 在 `.env` 填写容器内可访问的 `FMA_MODEL_URL`、`FMA_MODEL_KEY` 和 `FMA_MODEL_FAST`、`FMA_MODEL_STANDARD`、`FMA_MODEL_STRONG` 三档已部署模型 ID。配置模型单价，重建使用这些配置的服务。用 `docker compose ps` 检查 API、worker 和 scheduler 的健康状态。
2. 给 `FMA_RESEARCH_BUDGET_CONFIG` 配置 JSON 对象。每个维度使用 `{"limit":数值,"reserve":数值}`，维度为 `tokens`、`cost_cny`、`tool_calls`、`execution_ms`、`recoveries`，其中费用默认取工作区设置。任一必需维度缺失，研究会等待补齐初始预算。按研究类型配置时，顶层使用 `defaults` 和 `profiles`，后者可按 `simple_query`、`calculation`、`deep_research` 覆盖维度。启动时记录生效快照和版本。运行中扩额还需管理员设置工作区上限，发起人在待办中确认增量及执行范围。
3. FinanceKB 取数前设置相应域的 `FMA_FINANCEKB_*_URL` 和 `FMA_S5_DATA_ENABLED=1`，启用所需工具并登记来源授权、可保留范围和有效期。握手成功表示工具可发现。用有权访问的标的和日期核验实际覆盖。程序化研究另需启用 `FMA_S4_SANDBOX`、准备 JS/Python 沙箱镜像并配置只读工具清单。构建命令为 `docker compose --profile s4-images build sandbox-js-image sandbox-python-image`。语义记忆需在 `.env` 设置 `DASHSCOPE_API_KEY`、`FMA_S5_SEMANTIC_MEMORY=1`、`FMA_S5_EMBED_WORKSPACES`，并使用 `docker compose --profile s5-memory up -d` 启动 Qdrant。
4. `FMA_SOURCE_PRIORITY` 可配置已登记来源的优先顺序，默认留空，未消解的数值冲突会阻塞依赖步骤。`FMA_CHECKPOINT_DAYS`、`FMA_LOG_DAYS`、`FMA_AUDIT_DAYS` 默认为 30、30、180 天。调度器定期回收，到期审计对存在成果或活跃研究的工作区保守留存。

## 开发与隔离验收

后端使用 Python 3.12 和 uv。执行 `uv run --locked pytest -q` 运行契约测试。前端在 `web/` 下执行 `npm ci` 和 `npm run build`，生产构建含 TypeScript 类型检查。前后端联调从 Compose 的 Web 入口访问。显式绑定工作区根目录时，API 只接受 `WORKSPACE_BIND_ROOTS` 中已挂载且可写、且不与其他工作区重叠的路径；默认不填路径则写入 `/workspaces/{id}` 隔离卷。工作区名称含归档全局唯一；升级脚本若发现历史重名会列出冲突并停止。

为验收选择全新的项目名和空闲的环回端口，然后执行：

阶段 1 和 2 的脚本会读取待测 API 镜像的 Alembic head，将 P0 独立 DDL 在临时参考库中升级至同一版本，再对比 public schema。历史复验应预先启动对应版本的镜像，并给脚本传入 `--already-started`。

```shell
python scripts/verify/verify_stage1.py --project fma-stage1-review01 --port 18181
python scripts/verify/verify_stage2.py --project fma-stage2-review01 --port 18282
python scripts/verify/verify_stage3.py --project fma-stage3-review01 --port 18380
```

第三阶段脚本另起隔离项目检查会话幂等、忙时排队、来源查询及数据库结构。真实模型和 MCP 验收使用 `.env` 配置的端点与密钥。

脚本检查项目没有既有容器、网络和卷，构建并启动独立环境，核对数据库结构与定稿 SQL、沙箱约束和健康接口。随后在专用环境写入数据库见证行、版本化对象和工作区文件，分别执行重启与强制重建，再按原 ID 和内容哈希读回。验收环境会保留供复核。已单独核验空环境并手工启动专用验收栈时，可使用 `--already-started` 从启动后的检查继续。

数据库初始迁移保存了 [P0 定稿 SQL](docs/sql/p0_schema.sql) 的独立快照，并校验其规范化换行后的 SHA-256。后续通过新增 Alembic revision 和更新设计 SQL 演进；验收脚本比较迁移结果与设计 SQL 各自创建的实际数据库结构。

备份使用 `python scripts/ops/release_backup.py backup --project <项目名> --store <备份目录> --quiesce`。快照包含 PostgreSQL、MinIO、默认工作区、Redis 和文件表引用的显式绑定附件。备份目录包含连接器凭据和业务数据，应限制访问。恢复使用 `restore --project <新项目名> --store <备份目录> --snapshot <快照名>`。快照包含绑定附件时，另传 `--bind-writable <空目录>`，启动恢复项目时将 `FMA_BIND_WRITABLE` 指向同一目录。

提交前运行 `git diff --check HEAD`；暂存后运行 `git diff --cached --check`。仓库同时检查 LF 和 CRLF 文本中的行末空格。
