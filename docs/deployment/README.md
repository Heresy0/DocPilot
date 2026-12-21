# 合同工作区部署与验收

v0.2.1 请先阅读[暂存回收、恢复与回退](upgrade-021.md)。

Linux 云端使用[生产配置、人工审批发布及恢复手册](cloud.md)。本页的演示账号、开发身份服务和本机端口仅用于隔离环境。

此入口启动独立的前端镜像与合同 API、迁移、Outbox 发布器、Worker、PostgreSQL 和 RabbitMQ。Caddy 托管网页，默认只有前端发布到本机回环。Python 服务共用后端镜像，原件卷只挂载到需要原件的服务。参见[前端部署、入口验证与回退](frontend.md)。`local-oidc` 额外启动本机 Keycloak，`local-redis` 提供可选的限流后端。方案见 [合同平台 V1](../architecture/contract-platform.md)。

支持付款、续约、解除、违约责任四类条款，可以在一次查询中对比多个主题。逐条返回版本与原文位置，历史查询需固定合同和版本。详见[结构化查询](../architecture/structured-query.md)和[原件与扩展功能](../architecture/expansion.md)。

## 目录迁移与已有实例

以下命令使用仓库根目录作为工作目录。对已运行的环境，先核对原项目名、配置、外部文件、卷和端口。保留现有凭据和用户绑定。升级代码不会自动迁移运行数据。

| 用途 | 当前入口 |
| --- | --- |
| 启动演示和生成样例 | `python -m scripts.development.quickstart` 和 `python -m scripts.development.demo <新目录>` |
| 构建镜像 | [API](../../deploy/docker/Dockerfile.api) · [前端](../../deploy/docker/Dockerfile.frontend) · [重排](../../deploy/docker/Dockerfile.rerank)，构建上下文均为仓库根目录 |
| 启动服务 | [基础 Compose](../../deploy/compose/compose.yaml) 与同目录覆盖文件。按用途显式指定 `--env-file` 和 `-f` |
| 身份与监控 | [身份域导入模板](../../deploy/keycloak/contracts-realm.json)仅用于新建环境。已有用户沿用原 Keycloak 的 `sub`。[监控配置](../../deploy/monitoring/) 按部署组合挂载 |
| 管理和备份 | [运维脚本](../../scripts/operations/) · [恢复操作](operations.md) · [切换与回退](frontend.md) |

旧版配置若引用原宿主机路径，先保留挂载源，在隔离环境执行 `docker compose … config --quiet` 并核对文件存在性。正式切换前检查备份和回退镜像。数据库迁移入口仍为 `python -m backend.app.contracts migrate`，仅整理源码目录无需执行迁移。

## 一条命令启动独立演示

在仓库根目录执行以下命令。需 Python 3.12 和 Docker Compose v2，首次运行需联网构建前端和后端镜像。Node 只在前端构建阶段使用。

~~~sh
python -m scripts.development.quickstart
~~~

这是本机演示专用的全新部署。程序生成独立的 Compose 项目、卷、Keycloak 身份域、演示用户、原件存储密钥、缓存密钥和仪表板密码。资源配置和登录信息保存在 Git 忽略的 `.secrets/lab-demo/` 中。妥善保存此目录，限制宿主机文件权限。演示只允许回环访问，不要把测试用户和开发模式的身份服务暴露到公网。

- 在 [18012](http://127.0.0.1:18012/) 登录。`login.txt` 第一行是用户名，第二行是密码。身份服务监听 18182。首次启动会自动绑定本地演示用户，正式身份绑定见下文。
- [18312](http://127.0.0.1:18312/d/contract-ops) 提供仪表板，账号 `admin` 的密码保存在 `keys/dashboard_password.key`。
- 默认 OCR、原件双写、解析产物归档、拆分 Worker、缓存和监控均开启，查询走词法检索。运行 `python -m scripts.development.quickstart --action stop` 停止，`--action start` 恢复，`--action status` 查看状态。停止保留命名卷。
- 初次加 `--action prepare` 只生成私有配置并验证 Compose，随后用 `--action start` 启动。已备齐本机镜像时，首次执行可加 `--offline-image enterprise-contract-platform:local --offline-frontend-image docpilot-frontend:local`，两个标签必须不同。默认端口冲突可指定 `--name second --ports 29012 29182 29312`，以后管理这个实例也使用相同的 `--name`。旧版单镜像演示请沿用创建它的代码版本和原启动文件。
- 在已有部署上升级前，请先阅读[运行维护](operations.md)，不要用新的演示凭据替换现有数据卷的账号。

## 手动启动基础部署

在仓库根目录复制 `deploy/compose/.env.example` 为 `deploy/compose/.env`。将三个 `REPLACE_WITH_…` 密码设置为独立的本机密码。连接串插值把 PostgreSQL 和 RabbitMQ 密码作为 URL 的组成部分，请使用 URL 安全字符，例如随机十六进制值。这个 `.env` 由 Git 忽略。

```sh
docker compose --env-file deploy/compose/.env -f deploy/compose/compose.yaml -f deploy/compose/compose.options.yaml --profile local-oidc up --build -d
docker compose --env-file deploy/compose/.env -f deploy/compose/compose.yaml -f deploy/compose/compose.options.yaml --profile local-oidc ps -a
```

`migrate` 会先对合同数据库应用合同专用的 Alembic 迁移。它退出码为 `0` 后，API、发布器和 Worker 会启动。API 健康后，Caddy 在 `127.0.0.1:8012` 接收请求。该端口可以用 `CONTRACT_PORT` 覆盖，后端的 8000 保留在容器网络内。通过 [API 就绪检查](http://127.0.0.1:8012/health/ready) 确认数据库已可用。需要 Redis 时，将 `CONTRACT_REDIS_URL` 设置为 `redis://redis:6379/0` 并同时启用 `local-redis`。

## 开通登录

1. 打开 [本机 Keycloak](http://127.0.0.1:8182)。用 `.env` 里的引导管理员登录管理台，在 `contracts` realm 下创建普通演示用户，设置密码并复制用户详情中的 ID，也就是该用户访问令牌的 `sub`。
2. 用复制到的 ID 绑定合同数据库中的用户。`--tenant`、`--department` 和 `--user` 可按需指定。

   ```sh
   docker compose --env-file deploy/compose/.env -f deploy/compose/compose.yaml -f deploy/compose/compose.options.yaml exec api python -m backend.app.contracts bootstrap --subject KEYCLOAK_USER_ID
   ```

3. 打开 [合同档案工作台](http://127.0.0.1:8012/)，使用该演示用户登录。

本机 realm 启用授权码流程和 PKCE S256，并在访问令牌中加入 `contract-workspace` 受众。切换端口时，同时更新浏览器地址、公开 issuer 与回调地址。Keycloak 会保留已有 realm，首次导入后可在管理台更新 `contract-workspace` 客户端的回调和 Web Origins。接企业身份服务时使用可验证的 HTTPS issuer、容器可访问的 JWKS 地址和正确的受众，启动命令省略 `local-oidc`。本机 `start-dev` 用于回环演示。 [Keycloak 容器启动与 realm 导入](https://www.keycloak.org/server/containers)

## 合成合同演示

在安装了项目 Python 依赖的宿主机执行下面的命令，生成六份合成文本 PDF 与各版本的字段、引用页码和期望原文。

```sh
python -m scripts.development.demo tmp/contract-v1-demo
```

按 `manifest.json` 为五个合同编号建档，先上传 `HT-001` 的 V1，再上传 V2。根据清单核定版本字段。对「明川科技有限公司」运行付款条款对比，`HT-001` 当前版本应引用第 2 页的 45 日，`HT-002` 引用第 2 页的 15 日，`HT-003` 显示证据不足。显式查询 `HT-001` 的 V1，应可引用原件第 2 页的 30 日。可选择已有的失效或扫描件测试文件演示新版本被拒绝时旧版继续可查。

## 向量检索配置

默认 `lexical` 用本地 BM25 检索 SQL 授权版本的分块，可以离线运行演示。需要混合检索时，给合同部署准备可达的 Milvus 和授权的 1024 维嵌入服务。将 `CONTRACT_VECTOR_MODE` 设为 `milvus`，填写 `CONTRACT_MILVUS_URI`、独立的 `CONTRACT_MILVUS_COLLECTION` 与 `CONTRACT_EMBEDDING_*`。

令牌文件使用容器路径。运行时可用 Compose 覆盖文件将只读凭据分别挂给 API 和 Worker。Worker 的写令牌配置用 `CONTRACT_MILVUS_WRITE_TOKEN_FILE`。在首次上传前，使用有创建和加载权限的合同向量账号初始化集合。

```sh
docker compose --env-file deploy/compose/.env -f deploy/compose/compose.yaml -f deploy/compose/compose.options.yaml run --rm --no-deps document-worker python -m backend.app.contracts initialize-vectors
```

同一部署中的 API 和 Worker 使用同一向量模式、嵌入模型与集合。数据库迁移完成、集合初始化后，可补建已有的已发布版本，包括历史版本：

```sh
docker compose --env-file deploy/compose/.env -f deploy/compose/compose.yaml -f deploy/compose/compose.options.yaml exec document-worker python -m backend.app.contracts backfill-vectors
docker compose --env-file deploy/compose/.env -f deploy/compose/compose.yaml -f deploy/compose/compose.options.yaml exec document-worker python -m backend.app.contracts backfill-vectors --apply
```

第一条命令只列出计划。实际补建逐版本提交就绪记录，可在中断后续跑。补建期间版本仍可使用词法检索。比较响应中的 `retrieval_mode=hybrid` 表示该版本确有通过授权和版本校验的向量命中。恢复数据库后若继续使用同名集合，可加 `--verify-existing` 校验已登记版本并修补缺少的向量。独立混合验收用法见 [混合检索验收](../evaluation/hybrid-smoke.md)。

可独立设置 `CONTRACT_SUMMARY_BASE_URL`、`CONTRACT_SUMMARY_API_KEY` 和 `CONTRACT_SUMMARY_MODEL`，让兼容 OpenAI 接口的模型选取付款或续约原句。三个参数一起配置。API 会核验返回片段属于查询允许的原文，默认使用本地原句摘录。

Docker Desktop 上可用独立的 [本机模型部署](local-models.md) 启动 Milvus 与 ONNX 重排，并连接宿主机 Ollama，合同片段在本机处理。

## 查询与恢复

- 内部 `http://api:8000/metrics` 提供任务状态数量、待投递 Outbox、已完成阶段平均耗时和查询降级计数。重试和发布检查以合同任务记录为准。
- 查询队列积压时可执行 `docker compose --env-file deploy/compose/.env -f deploy/compose/compose.yaml -f deploy/compose/compose.options.yaml exec rabbitmq rabbitmqctl list_queues -p contracts name messages_ready messages_unacknowledged`。如修改了 vhost，使用对应名称。
- 运行多副本时，在 `up` 命令追加 `--scale document-worker=2`。PostgreSQL 的任务认领和租约负责协调执行。
- 可定期运行 `docker compose --env-file deploy/compose/.env -f deploy/compose/compose.yaml -f deploy/compose/compose.options.yaml exec api python -m backend.app.contracts recover-orphans` 来清理超过 24 小时且未被版本引用的合同目录临时文件。
- 备份应包括合同 PostgreSQL、原件卷，以及部署使用的身份绑定。启用 Milvus 时按业务版本保留向量集合或准备可重复的索引重建。短期停机使用 `stop`，留存命名卷。

## 自动验证

合同 [独立 CI](../../.github/workflows/contracts-ci.yml) 运行前端类型检查和构建、Node 单测、浏览器交互和布局检查、Python 离线用例、真实 PostgreSQL 与 RabbitMQ 测试、Compose 配置和从空库的部署冒烟。通过 Caddy 访问公开配置、静态资源、受保护的 API 和原件，同时验证内部指标路径没有暴露。冒烟使用隔离 Keycloak realm 的临时服务账号签发 JWT，依次验证上传、Worker 发布、成员范围筛选、逐合同对比和历史原件读取。CI 的混合部署测试使用真实 Milvus 与可重复的模型替身。浏览器 PKCE、引用点击、真实模型与故障演练独立验收，见[评测说明](../evaluation/quality.md)。
