# Go 向量同步 Worker

这个 Worker 通过 PostgreSQL 的 `vector_sync_jobs` 同步 Milvus。`--run` 消费删除任务，`--run --all-operations` 消费写入和删除任务，并定期回收孤儿向量。文档索引 Job 继续由 Python 索引 Worker 执行。

## 本地运行

在 Go Worker 目录运行 `go test ./...`。配置好 `VECTOR_SYNC_TEST_DATABASE_URL` 后，`go run . --once` 会认领并预览一条到期任务，退出时回滚认领事务。

本地联调使用名称以 `_test` 结尾的回环 PostgreSQL 库，以及在本机 Milvus 中建好并加载的 `vector_sync_worker_test` 测试集合。PostgreSQL 测试库使用项目的 `vector_sync_jobs` 表结构。用 `VECTOR_SYNC_TEST_MILVUS_URI` 设置带端口的回环地址。测试实例开启认证时，用 `VECTOR_SYNC_TEST_MILVUS_TOKEN` 提供凭据。测试变量优先从进程环境读取，再从仓库根目录的 `.env` 读取。

`go run . --once --delete-test` 会发送实际的删除请求并提交任务状态。确认删除时同时查询 PostgreSQL 的任务状态和 Milvus 的匹配向量。失败会持久化重试或终态，因此命令正常退出只表示本轮事务正常处理。

## 使用统一工作台模板

以下命令适用于使用仓库根目录 `compose.unified.yaml` 的目标部署。默认由 Python 消费通用知识库的同步任务。采用 Go 时使用独立的 `vector-sync-go` profile；两个 Worker 应连接同一通用知识库数据库与集合。共享制造库的 ERP Worker 使用自己的队列和配置。

需要让同一对 Worker 处理通用、ERP 和 MES 队列时，使用[多工作区 Worker 路由](../../deploy/unified_workspace/README.md#可选的多工作区-worker-路由)。该组合的 `workers` profile 启动 Python 文档索引与 Go 全量向量同步。Go 根据 `WORKER_ROUTES_FILE` 读取启用索引的路由，以及各路的 PostgreSQL 文件、Milvus 集合和写令牌。原件卷挂载在 Python 容器中，质量评估可通过独立的 `quality-evaluation` profile 启用。

在目标部署的私有目录新建 `vector-sync-go.env`，按下列变量填写 `knowledge.env` 里的对应值。服务名应在依赖网络内可解析。

| Go 变量 | `knowledge.env` 对应变量 |
| --- | --- |
| `VECTOR_SYNC_DATABASE_URL` | `DATABASE_URL`，支持现有的 `postgresql+psycopg://` URL |
| `VECTOR_SYNC_MILVUS_URI` | `MILVUS_URI` |
| `VECTOR_SYNC_MILVUS_COLLECTION` | `MILVUS_COLLECTION` |

Compose 将现有 `knowledge-worker.token` 只读挂载，再通过 `VECTOR_SYNC_MILVUS_TOKEN_FILE` 提供给 Go。目标机器上的挂载文件需能被容器内 UID `10001` 读取。下列 `test -r` 只检查容器运行身份是否有读取权限。连接串和令牌使用私有配置文件。

在用于 Compose 插值的私有 `compose.env` 中设置下面的变量。`UNIFIED_INDEX_WORKER_IMAGE` 给 Python 索引 Worker 一个独立镜像标签。

| 模式 | `VECTOR_SYNC_ENABLED` | `VECTOR_SYNC_DELETE_ENABLED` | 同步队列与回收 |
| --- | --- | --- | --- |
| Python 默认 | `true` | `true` | Python 写入、删除并回收孤儿向量 |
| Go 仅删除 | `true` | `false` | Go 消费删除，Python 消费写入并回收孤儿向量 |
| Go 全接管 | `false` | `true` | Go 消费写入和删除并回收孤儿向量 |

全接管示例：

```dotenv
VECTOR_SYNC_ENABLED=false
VECTOR_SYNC_DELETE_ENABLED=true
UNIFIED_INDEX_WORKER_IMAGE=enterprise-knowledge-index-worker:vector-sync-go
```

用当前源码构建两个 Worker 镜像。切换模式时，先停止旧 Go Worker，再用新设置重新创建 Python 索引 Worker，等它健康后启动 Go。构建新 Python 镜像是为了让它读取全接管开关。

```powershell
$composeArgs = @('--env-file', 'tmp/unified-workspace-portable/compose.env', '-f', 'compose.unified.yaml', '--profile', 'vector-sync-go')
docker compose @composeArgs config --quiet
if ($LASTEXITCODE -ne 0) { throw 'Compose 配置无效' }
docker compose @composeArgs build index_worker vector_sync_worker
if ($LASTEXITCODE -ne 0) { throw 'Worker 镜像构建失败' }
docker compose @composeArgs run --rm --no-deps --entrypoint /bin/sh vector_sync_worker -ec 'test -r /run/secrets/milvus_worker_token'
if ($LASTEXITCODE -ne 0) { throw 'Go Worker 无法读取 Milvus 令牌挂载' }
docker compose @composeArgs stop vector_sync_worker
if ($LASTEXITCODE -ne 0) { throw '旧 Go Worker 停止失败' }
docker compose @composeArgs up -d --no-deps --pull never index_worker
if ($LASTEXITCODE -ne 0) { throw 'Python 索引 Worker 更新失败' }
docker compose @composeArgs up -d --pull never vector_sync_worker
docker compose @composeArgs ps vector_sync_worker index_worker
```

Go 容器出错退出时最多重启三次。排查启动问题时用 `docker compose @composeArgs logs vector_sync_worker`，并检查私有变量和只读令牌挂载。

## Prometheus 监控

连续运行的 Worker 在 `VECTOR_SYNC_METRICS_ADDR` 有值时提供 `GET /metrics`。本地可用 `127.0.0.1:9091`，统一 Compose 在依赖网络上使用 `vector-sync-worker:9091`。`--once` 两种模式只运行单次任务。

启用 Go Worker 后，在运行 Prometheus 的项目目录，将 `monitoring/vector-sync-targets/vector-sync-worker.json.example` 复制为同目录的 `vector-sync-worker.json`。Prometheus 会自动发现该目标。同一个 Prometheus 与 Worker 需要加入相同的依赖网络。停用 Go Worker 时移除目标文件，或将内容改为 `[]`。

| 指标 | 含义 |
| --- | --- |
| `enterprise_vector_sync_worker_job_attempts_total` | 已提交任务的次数，按 `delete` 或 `upsert`、`succeeded`、`retry` 或 `failed` 分组 |
| `enterprise_vector_sync_worker_job_attempt_duration_seconds` | 从认领任务到成功提交状态的耗时分布 |
| `enterprise_vector_sync_worker_polls_total` | 成功处理、空队列、事务错误的轮询次数 |
| `enterprise_vector_sync_worker_last_successful_poll_timestamp_seconds` | 最近一次成功轮询的 Unix 时间戳，空队列也会更新 |
| `enterprise_vector_sync_worker_orphan_cleanup_runs_total` | 全接管模式下孤儿向量回收的运行结果 |
| `enterprise_vector_sync_worker_orphan_generations_deleted_total` | 已删除的孤儿索引版本数 |

`up{job="enterprise-vector-sync-worker"}` 表示 Prometheus 能否抓取。结合轮询错误和成功轮询时间可以判断 Worker 能否持续访问数据库。多路由模式可用 `route` 标签按配置中的路由名称查看指标。任务类型和结果使用固定标签值。

## 切回 Python

先停止 Go，再将 `compose.env` 中的 `VECTOR_SYNC_ENABLED` 和 `VECTOR_SYNC_DELETE_ENABLED` 都改为 `true`。使用同一 Compose 项目仅重新创建 Python 索引 Worker。

```powershell
docker compose @composeArgs stop vector_sync_worker
if ($LASTEXITCODE -ne 0) { throw 'Go Worker 停止失败' }
# 更新 compose.env 后执行下一行。
docker compose @composeArgs up -d --no-deps --pull never index_worker
```
