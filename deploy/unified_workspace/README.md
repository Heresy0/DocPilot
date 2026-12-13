# 通用知识库部署

[应用模板](../../compose.unified.yaml)通过 [Caddy](../../Caddyfile) 只在本机 8000 端口提供通用知识库。合同平台使用独立的发布配置和数据。模板适用于已准备好依赖的新环境，不会自动恢复数据或重建索引。

## 准备配置

使用支持原样读取环境文件的 Docker Compose 2.30 或更高版本。将三个示例复制到仓库中被 Git 忽略的私有目录。

```powershell
New-Item -ItemType Directory -Force -Path tmp/unified-workspace-portable
Copy-Item deploy/unified_workspace/.env.example tmp/unified-workspace-portable/compose.env
Copy-Item deploy/unified_workspace/common.env.example tmp/unified-workspace-portable/common.env
Copy-Item deploy/unified_workspace/knowledge.env.example tmp/unified-workspace-portable/knowledge.env
```

以上复制步骤只用于新目录，保留已经填写的配置。设置外部网络、原件卷、通用数据库及其 schema、Redis、模型、Milvus 集合和 Keycloak 客户端。确认数据库权限、用户绑定、原件、分块与向量属于同一套备份。将只读和索引账号凭据分别放在私有目录的 `knowledge-api.token` 和 `knowledge-worker.token`。服务环境文件使用原始值，不额外套引号。不要把凭据提交到 Git。

## 检查与启动

```powershell
docker compose --env-file tmp/unified-workspace-portable/compose.env -f compose.unified.yaml --profile workers config --quiet
docker compose --env-file tmp/unified-workspace-portable/compose.env -f compose.unified.yaml --profile workers up --build -d
```

默认服务为网关和通用 API。省略 `--profile workers` 可以不启动索引和质量任务。确认其他入口未占用端口或重复消费任务。检查 `/health/ready`、登录回调和原件访问。现有本机环境继续使用私有启动脚本，避免重复部署。


## 可选文档列表缓存

文档列表缓存默认关闭。启用前，先确认目标工作区的 PostgreSQL
已应用 `4d2f7a9c1b60` 迁移，并准备一个该 API 可以访问的独立 Redis。

只在需要启用的工作区配置。以通用工作区的 `knowledge.env` 为例：

```dotenv
DOCUMENT_LIST_CACHE_REDIS_URL=redis://document-list-cache:6379/0
DOCUMENT_LIST_CACHE_NAMESPACE=dev-knowledge
```

将示例主机名替换为实际 Redis 地址。命名空间按部署和工作区区分。
修改后按部署流程重新创建对应的 API 容器，使它读取新的环境变量。

Prometheus 抓取该 API 的 `/metrics` 后，可以用下面的查询观察
最近 30 分钟的命中、未命中、坏数据和 Redis 读取错误：

```promql
sum by (result) (increase(enterprise_document_list_cache_reads_total[30m]))
```

要关闭缓存，将对应工作区的 `DOCUMENT_LIST_CACHE_REDIS_URL` 置空，
再重新创建对应的 API 容器。
