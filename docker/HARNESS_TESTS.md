# 隔离 Harness 验收

从仓库根目录运行。配置不发布宿主端口，使用独立数据库、对象存储和沙箱卷。测试凭证仅用于一次性本地环境。

```powershell
docker compose -f docker/harness-test.yml --profile build-images build
docker compose -f docker/harness-test.yml run --rm test
```

默认项目名为 `fma-harness-test`，结果位于 `output/harness-tests/tests.xml`。可通过 `-p` 使用独立项目名，通过 `FMA_TEST_RESULTS` 设置输出目录。沙箱的项目名、卷名随 Compose 项目名解析。

全量测试会写入研究、回合和队列记录。再次执行完整回归应使用新的项目名和测试卷，或新建名称以 `_s1_test` 结尾的数据库并设置 `FMA_TEST_DB`。不要把生产数据库用于测试。

普通回归使用离线模型。真实模型用例在 `tests/acceptance/test_harness_live_model.py`，需要显式设置 `FMA_HARNESS_LIVE=1` 并通过进程环境注入 `MODEL_URL/KEY/FAST/STANDARD/STRONG`；每个用例最多 4 次模型请求。模型验收与真实金融来源验收分开记录。

额外条件验收：

- `test_bound_upload_lifecycle.py` 需要一次性 `/mnt/bind` 挂载及 `WORKSPACE_BIND_ROOTS=/mnt/bind`。
- `test_iwencai_gateway.py` 使用 `docker/iwencai-test.yml` 中的合成上游，验证 25 个工具的真实 HTTP MCP 传输、授权和证据保存；它不是问财真实数据验收。
- `test_s8_release.py` 需要独立空数据库和 `FMA_S8_TEST=1`。

2026-12-10 的版本化 Compose 冒烟使用已有本地测试镜像，验证了架构、契约和真实 Docker 沙箱共 34 项。新测试 Dockerfile 按生产镜像列出相同的文档解析/导出系统依赖，并安装锁定的开发测试依赖。
