# 合同平台运行维护

## 部署选择

[一键演示和基础部署](README.md)说明从零配置的方法。由单镜像切换到双镜像时，先阅读[入口切换与回退手册](frontend.md)。已有实例升级时沿用原项目名、环境文件、网络、持久卷、身份客户端和密钥。下列文件按表中顺序叠加。

| 文件 | 服务和作用 |
| --- | --- |
| `compose.yaml` | 前端 Caddy、API、迁移、Outbox、文档 Worker、PostgreSQL、RabbitMQ。可选 `local-oidc` 和 `local-redis` |
| `compose.options.yaml` | 新开发环境的 OCR、本地分析和缓存参数。一键演示自动加载，现有发布沿用原启动文件组合 |
| `compose.local-models.yaml` | 本机混合模式的 Milvus、重排和模型网络。预先准备[模型及私有参数](local-models.md) |
| `compose.services.yaml` | 独立的索引 Worker、加密缓存 Redis、合同 MinIO 与初始化任务 |
| `compose.services.local.yaml` | 当且仅当启用上面两项时，让索引进程加入本机模型网络 |
| `compose.artifacts.yaml` | 每轮结束 300 秒后再扫描已发布版本，核对解析 JSON 和复核后的新快照 |
| `compose.monitoring.yaml` | 队列采集、Prometheus、Alertmanager 和 Grafana |

新建手动部署时，先填充基础 `.env`，为新服务生成独立密钥。以下 Bash 示例使用本地登录、词法模式、双队列与监控。外部 Keycloak 需使用正确的 issuer、受众和 JWKS，去掉 `--profile local-oidc`。启用 OCR 时在基础环境文件设置 `CONTRACT_OCR_ENABLED=true`。

```bash
python -m scripts.operations.service_secrets --directory .secrets/contracts
compose_contracts() {
  docker compose --project-name contract-local \
    --env-file deploy/compose/.env --env-file .secrets/contracts/services.env \
    -f deploy/compose/compose.yaml -f deploy/compose/compose.options.yaml -f deploy/compose/compose.services.yaml \
    -f deploy/compose/compose.artifacts.yaml -f deploy/compose/compose.monitoring.yaml \
    --profile local-oidc "$@"
}
compose_contracts config --quiet
compose_contracts build api frontend
compose_contracts up -d --no-build --wait
compose_contracts ps -a
```

混合模式需要再引入模型环境文件和两个带 `local` 的覆盖文件。按模型文档在首次上传前初始化独立集合。令牌通过只读文件挂载到实际读写向量的进程。默认单进程模式由文档 Worker 同时负责解析和索引。启用独立索引队列后，两个 Worker 分工处理，发布器与消费者需使用相同的队列配置。

## 任务与权限

- 「任务中心」按合同库、版本和状态核对进度，展开每次解析或索引执行。先解决文件、依赖或索引异常，再由有权限的编辑者重试。等待 OCR 复核的版本须先完成逐页确认。
- 「最近分析」按发起人和当前可读范围返回历史记录。打开依据前重新核对版本、片段和权限。追问保留上次查看的版本范围。
- 「操作审计」提供档案变更轨迹。「系统管理」支持直接授权、部门继承和撤销。管理员确认目标对象及当前权限后保存。遇到 HTTP 409 先刷新复核，避免覆盖另一位管理员的修改。「权限变更」保存修改前后权限。不得仅依靠前端隐藏按钮控制访问。
- 令牌校验要求正确的签发方、受众、签名和有效时间。若刚登录即返回 401，先核对主机、虚拟机及身份服务时钟和签发时间，再检查 JWKS 可达性。403 可检查本地用户绑定和启用状态。不要将令牌、完整凭据、真实合同或私有配置写入日志和仓库。

## 原件、解析结果和缓存

原件卷和专用 MinIO 保存相同内容。原件写入使用条件创建并下载核对字节数及 SHA-256。解析归档在独立进程内只读扫描 PostgreSQL，把来源锚点、片段、字段、条款及复核结论保存到 `contracts/v1/<租户>/parsed/<版本>/<摘要>.json`。内容变更生成新对象，已存在的对象必须可读且字节一致。仅保存同片段中多个主题的共用来源关系。旧版本和修正前快照可能包含敏感信息，需独立管理保留周期、授权和外部备份。

```bash
compose_contracts exec -T api python -m backend.app.contracts originals --mode check
compose_contracts exec -T contract-artifacts python /opt/contracts/contract_artifacts.py --mode check
```

`check` 只检查。补齐已有原件可明确使用 `--mode backfill`。原件命令的 `--mode restore` 只补缺失的本地文件，不替换已有文件。先在隔离卷演练。解析命令的 `--mode backfill` 对当前内容执行条件创建和回读。它不恢复数据库。运行检查须核对数量和 `errors`，并检查归档进程日志。

限流和业务缓存使用不同的 Redis 实例。向量、元数据和查询中间结果的默认有效期分别是 600、300、60 秒。缓存值使用 AES-GCM，访问范围和版本受服务端校验。缓存清空后可以重新计算，密钥不可随意替换。

## 监控与故障处理

- `/health/ready` 用于就绪检查。`/health/dependencies` 检查已配置依赖。`/metrics` 提供任务、阶段、缓存和请求性能指标。Caddy 只代理 `/health/ready`。依赖详情和指标通过内部 `api:8000` 访问，Prometheus 仍使用原采集目标。
- Grafana 默认仅监听 [127.0.0.1:8312](http://127.0.0.1:8312/d/contract-ops)。登录账号 `admin`，初始密码取自生成的 `dashboard_password.key`。快速部署使用其单独的端口和密钥。
- [八条规则](../../deploy/monitoring/alerts.yml)覆盖服务不可用、死信、积压、租约超时、失败任务、HTTP 错误、慢检索和嵌入失败。Alertmanager 默认只保留本地状态，未配置外部接收人。失败任务告警包括历史失败记录，调查后再决定是否重试。
- 先查失败阶段、队列和租约，再核验当前版本的索引覆盖。修复索引前先运行 `python -m backend.app.contracts backfill-vectors --verify-existing` 检查计划，在具备写权限的进程中加 `--apply` 执行。任务仍在处理时避免手动重复发布。

## 升级与回退

1. 记录运行镜像摘要、版本指针、表结构、行数和原件校验值，核对业务授权和向量数量。冻结写入，排空队列和 Outbox，单独列出人工复核项。
2. 备份 PostgreSQL、原件卷、对象存储及版本、向量和身份配置。在断网副本恢复，验证原镜像读取、升级、候选读取、原镜像再次读取，比较所有旧列和原件。密钥与备份分开保管。单机双份副本无法覆盖主机或磁盘整体故障。
3. `contract0007` 在 `contract0006` 基础上增加 `contract_access_audit`。先验证迁移差异，执行合同迁移，随后只切换对应应用和新增服务。已有卷不能改名，避免使用 `down -v`。
4. 检查登录跳转、匿名拒绝、合同列表、历史原件、授权、队列、向量和监控。若需回退，先停止新写入并排空两个队列，按原配置恢复已验证兼容的应用镜像。保留新表、原件、副本和审计。涉及数据恢复须另做副本核验和变更评估。
