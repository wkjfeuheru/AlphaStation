# Finance-MultiAgent

AlphaStation 本地金融投研工作台。用户在工作区发起研究，主 Agent 按授权组合规划和委派能力，通过直接工具调用或 `execute_code`（PTC）执行研究，交付时可复核引用、计算依据、审核结果与用途确认。开发顺序和各阶段验收依据见[实施计划](docs/07.实施计划.md)，页面见[交互原型](docs/prototype/index.html)，投研技能包位于 [skills](src/finance_multiagent/agents/skills/)。

## 一键部署前端测试环境

安装 Python 3 和 Docker Compose v2，启动 Docker 的 Linux 引擎后，双击仓库根目录的 `deploy.cmd`。也可以从终端运行 `python scripts/ops/deploy_ui.py`，自选端口时追加 `--port 8182`。

脚本首次运行时生成本地配置，后续复用 `.env`，按当前源码构建镜像、执行数据库迁移并启动服务。看到 `Workbench ready` 后打开 [前端测试工作台](http://127.0.0.1:8181)。测试实例的 Compose 项目名为 `fma-ui-test`，使用独立命名卷和 `var/ui-test/` 绑定目录。修改代码后再次双击即可更新，已有测试数据会保留。

运行 `docker compose -p fma-ui-test ps -a` 查看状态，运行 `docker compose -p fma-ui-test --profile iwencai --profile s5-memory stop` 停止测试实例。外部模型、数据源及研究预算沿用下方配置说明。

GitHub Actions 工作流位于 [ci.yml](.github/workflows/ci.yml)。推送或发起 PR 后，CI 在临时 Linux runner 上运行后端单元、架构、契约测试和前端测试，再执行同一部署脚本，检查首页、构建产物、反向代理和工作区 API。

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

`init` 运行 Alembic 迁移并初始化版本化存储桶，`sandbox-check` 验证非 root 沙箱。这两个服务完成后显示 Exited (0)。常驻 `scheduler` 负责定时任务触发，独立的 `worker` 容器执行作业和排队的会话。API 或 Worker 意外退出时，Docker 只重启对应容器，应用运行日志按 UTC 日期保存在 `research-logs` 卷中，例如 `docker compose exec scheduler ls /var/log/research`。会话排队和插话见[模块设计](docs/03.模块详细设计.md#11-消息排队和插话)。

定时任务每次自动新开对话，Scheduler 只派发用户任务，过期数据清理已迁至 Worker。详见[调度与核验](docs/03.模块详细设计.md#定时任务与自动对话)、[定时任务接口](docs/05.API接口设计.md#定时任务接口)和[升级与维护](docs/07.实施计划.md#定时任务升级与维护)。基础 Compose 已用同一后端镜像分别启动 API 和 Worker。配合 `--profile iwencai --profile s5-memory` 共 10 个常驻服务。不要同时启动组合后端。

- `GET /healthz` 返回进程版本和运行时长。
- `GET /readyz` 检查数据库版本是否与镜像迁移头一致、Redis、MinIO 存储桶、问财 MCP 和模型列表。启用语义记忆时还会检查 Qdrant 集合维度及距离配置。数据库、Redis 或 MinIO 任一不可用时返回 HTTP 503。其余依赖异常时返回 HTTP 200 和 `degraded`。
- Web 存活探针为 `/live`。Worker 和 Scheduler 独立检查自身心跳，Broker 通过私有 Socket 检查启用的沙箱镜像。
- `.env` 可配置云端 OpenAI-compatible 基础 URL、部署的三档模型 ID 与服务端 Key。探针通过模型列表校验配置。MCP 填容器可达的 Streamable HTTP 端点，探针执行 initialize 握手。Docker Desktop 访问宿主机服务可使用 `host.docker.internal`。实际研究还需要有效的模型调用配置、研究预算和相应来源的使用授权。
- 日常停止用 `docker compose stop`；启动用 `docker compose up -d`。容器重建时同一项目名复用数据库、Redis、对象存储和工作区命名卷；`down -v` 会删除这些数据。

## 发起第一项研究前

1. 在 `.env` 填写容器内可访问的 `FMA_MODEL_URL`、`FMA_MODEL_KEY` 和 `FMA_MODEL_FAST`、`FMA_MODEL_STANDARD`、`FMA_MODEL_STRONG` 三档已部署模型 ID。配置模型单价，重建使用这些配置的服务。用 `docker compose ps` 检查 api、worker 和 scheduler 的健康状态。
2. 给 `FMA_RESEARCH_BUDGET_CONFIG` 配置 JSON 对象。每个维度使用 `{"limit":数值,"reserve":数值}`，维度为 `tokens`、`cost_cny`、`tool_calls`、`execution_ms`、`recoveries`，其中费用默认取工作区设置。任一必需维度缺失，研究会等待补齐初始预算。按研究类型配置时，顶层使用 `defaults` 和 `profiles`，后者可按 `simple_query`、`calculation`、`deep_research` 覆盖维度。启动时记录生效快照和版本。运行中扩额还需管理员设置工作区上限，发起人在待办中确认增量及执行范围。
3. 配置问财 MCP 地址、服务令牌和上游凭据，启用 `FMA_S5_DATA_ENABLED=1`。按工作区登记访问授权、可保留范围和有效期。程序化研究需启用 `FMA_S4_SANDBOX=1`，并运行 `docker compose --profile s4-images build sandbox-js-image sandbox-python-image sandbox-bash-image`。启用[工作区长期记忆](docs/07.实施计划.md#工作区长期记忆启用与迁移)时为 JSONL 目录设置独立的可写挂载，并设置 Qdrant 密钥与工作区白名单。
4. 完整部署时运行 `docker compose --profile iwencai --profile s5-memory build` 和 `docker compose --profile iwencai --profile s5-memory up -d --no-build --wait`。初始化会迁移到当前镜像的 Alembic 头，升级前先备份并在隔离卷验证恢复。新建向量库首次发布前可通过 `docker compose exec worker python -c "from finance_multiagent.infrastructure.storage import embedding, vectors; p=embedding.provider(); vectors.Vectors(p.collection).ensure(p.dimensions)"` 创建并检查集合。
5. `FMA_SOURCE_PRIORITY` 可配置已登记来源的优先顺序，默认留空，未消解的数值冲突会阻塞依赖步骤。`FMA_CHECKPOINT_DAYS`、`FMA_LOG_DAYS`、`FMA_AUDIT_DAYS` 默认为 30、30、180 天。Worker 定期回收，到期审计对存在成果或活跃研究的工作区保守留存。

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

数据库初始迁移保存了 [P0 定稿 SQL](docs/sql/p0_schema.sql) 的独立快照，并校验其规范化换行后的 SHA-256。后续通过新增 Alembic revision 演进，当前结构和表约束见[数据库设计](docs/04.数据库设计.md)。

备份使用 `python scripts/ops/release_backup.py backup --project <项目名> --store <备份目录> --quiesce`。快照包含 PostgreSQL、MinIO、默认工作区、Redis 和文件表引用的显式绑定附件。备份目录包含连接器凭据和业务数据，应限制访问。恢复使用 `restore --project <新项目名> --store <备份目录> --snapshot <快照名>`。快照包含绑定附件时，另传 `--bind-writable <空目录>`，启动恢复项目时将 `FMA_BIND_WRITABLE` 指向同一目录。

提交前运行 `git diff --check HEAD`；暂存后运行 `git diff --cached --check`。仓库同时检查 LF 和 CRLF 文本中的行末空格。

### 查询结果缓存与金融成果审核

工作区管理员可在数据连接器设置中为已有来源授权启用查询缓存。默认上限为 0。参见[缓存时效、金融字段绑定与复算验收](docs/03.模块详细设计.md#查询缓存与金融字段)。
