# DocPilot 开发指南

[项目首页](../README.md) · [架构与阶段计划](architecture/contract-platform.md) · [运行维护](deployment/operations.md) · [CI](../.github/workflows/contracts-ci.yml)

## 目录与职责

DocPilot 采用模块化单体架构。前端独立构建，API 和后台任务共用后端代码、合同模型与权限规则。读代码时可以从下面三个入口开始。

| 我想了解 | 先看 | 再看 |
| --- | --- | --- |
| 浏览器如何请求服务 | [前端](../frontend/src/main.ts) 和 [Caddy](../deploy/caddy/Caddyfile) | [FastAPI 入口](../backend/app/main.py) 和 [路由清单](../backend/app/api/router.py) |
| 合同何时变为可检索 | [上传和版本](../backend/app/api/versions.py) 与 [任务处理](../backend/app/workers/) | [文档解析](../backend/app/documents/)、[条款和版本](../backend/app/contracts/) 与 [原件存储](../backend/app/storage/) |
| 为什么这次分析返回这些证据 | [查询接口](../backend/app/api/analysis.py) 和 [分析图](../backend/app/analysis/graph.py) | [逐份比较](../backend/app/analysis/comparison.py)、[检索](../backend/app/retrieval/) 和 [可见范围](../backend/app/security/) |

接口层处理 HTTP 参数和响应。普通比较与综合分析共用查询、权限和版本检查，业务模块不导入路由。配置和请求依赖放在 [core](../backend/app/core/)，数据库连接与模型放在 [db](../backend/app/db/)，运行指标、模型用量与追踪放在 [observability](../backend/app/observability/)。

| 工程任务 | 目录 |
| --- | --- |
| 数据库迁移、安装依赖、运行测试 | [迁移](../backend/migrations/) · [依赖](../backend/requirements/) · [后端测试](../backend/tests/) · [前端测试](../frontend/tests/) |
| 创建合成数据、跑评测、恢复演练 | [开发脚本](../scripts/development/) · [评测脚本](../scripts/evaluation/) · [运维脚本](../scripts/operations/) |
| 构建镜像、配置服务 | [Docker](../deploy/docker/) · [Compose](../deploy/compose/) · [Caddy](../deploy/caddy/) · [Keycloak](../deploy/keycloak/) · [监控](../deploy/monitoring/) |
| 查阅设计和验收依据 | [架构](architecture/) · [部署](deployment/) · [评测](evaluation/) · [前端清单](design/frontend.md) · [离线原型](design/prototype/) |

所有命令默认从仓库根目录执行。ASGI 入口为 `backend.app.main:app`，后台管理命令仍是 `python -m backend.app.contracts`。首次阅读可先运行下方的两项离线测试，无需启动 Docker 或配置模型。

## 从请求找到代码

开始前用 `git status --short --branch` 和 `git worktree list` 核对工作区。前端独立构建，Caddy 在同一站点提供页面和接口入口。

| 任务 | 从哪里开始 |
| --- | --- |
| 看页面如何加载和发出请求 | [前端入口](../frontend/src/main.ts) → [页面](../frontend/src/pages/) → [API 客户端](../frontend/src/api/client.ts) |
| 排查登录、续期或退出 | [浏览器会话](../frontend/src/auth/session.ts)、[运行配置](../backend/app/api/frontend.py) 和 [OIDC 校验](../backend/app/security/oidc.py) |
| 排查请求路由 | 本地开发看 [Vite 代理](../frontend/vite.config.ts)，交付镜像看 [Caddy](../deploy/caddy/Caddyfile)。`/api/` 下的业务请求和 `/ui/config` 由 FastAPI 处理 |
| 核对前端功能 | [界面与接口清单](design/frontend.md) · [前端测试](../frontend/tests/) · [切换和回退](deployment/frontend.md) |

## 跟一份合同走完上传、查询和回看

以“比较长汀智能科技有限公司的付款期限和违约责任”为例。先打开 [API 测试](../backend/tests/api/test_contracts.py)，搜索 `test_company_comparison_returns_payment_and_breach_sources_with_a_private_trace`。样例里，一份合同的付款期限从旧版 15 日改为 30 日，另一份只有违约条款。核对返回的两份合同，看看新版引用指向哪一页、缺少付款条款时如何表示，以及名称相似的公司和无权访问的合同如何被排除。

1. **接收请求。** [应用入口](../backend/app/main.py) 的 `create_app` 注册[统一路由](../backend/app/api/router.py)，其中包含[管理接口](../backend/app/api/administration.py)。请求字段见 [schemas.py](../backend/app/contracts/schemas.py)。从[版本接口](../backend/app/api/versions.py)的 `upload` 跟踪版本、原件和处理任务。
2. **解析与发布。** 从 [消息投递](../backend/app/workers/broker.py) 进入 [DocumentWorker.run](../backend/app/workers/worker.py)，跟踪 `_parse_version` 和 `_publish`。对照 [PDF 与 DOCX 解析](../backend/app/documents/ingest.py) 和 [字段提取](../backend/app/contracts/structured.py)。扫描页复核看 `submit_ocr_review`，[字段修正](../backend/app/api/reviews.py)看 `review_structured_field`。
3. **逐份比较。** 示例走 `POST /api/contracts/compare`。从[查询接口](../backend/app/api/analysis.py)的 `compare` 进入 [查询计划](../backend/app/analysis/query_plan.py)，再看 [execute_comparison](../backend/app/analysis/comparison.py) 如何确定公司、可读合同、版本和各主题的证据。检索顺序看 [search.py](../backend/app/retrieval/search.py)，向量和重排看 [retrieval/](../backend/app/retrieval/)。
4. **核对出处。** 按返回的合同 ID、版本 ID 和片段 ID 追到 `get_context`，对照 [原文证据](../backend/app/analysis/evidence.py) 核实页码和原句。[历史查询](../backend/app/analysis/history.py)从 `query_trace` 进入。查不到内容时，分别检查合同库授权、是否有已发布版本、该版本是否包含对应条款。

### 综合分析如何复用比较结果

`POST /api/contracts/analyze` 进入 [graph.py](../backend/app/analysis/graph.py) 的 `run_analysis`。先读 `Research.execute` 中的 LangGraph 连线，再跟踪 `plan → retrieve → read → summarize → finish`。`retrieve` 复用上面的 `execute_comparison`。按条件执行补充检索、[补充协议](../backend/app/contracts/amendments.py)、[版本差异](../backend/app/contracts/version_diff.py) 和辅助选句。`finish` 调用 `recheck` 再核对权限、版本和复核结果。

[主题解析](../backend/app/analysis/intent.py) 和 [辅助选句](../backend/app/analysis/synthesis.py) 独立授权。启用 Qwen 时，`qwen_plan_consent=true` 允许在检索前发送本次问题，即使最终没有命中。`generate=true` 和 `qwen_consent=true` 同时成立才允许发送本次问题、候选原句及必要的已复核比较项。翻页复用主题，追问单独授权。详见 [分析接口与数据范围](architecture/analysis.md)。

### 权限与数据从哪里查

- 从 [身份认证](../backend/app/security/oidc.py) 的 Keycloak `sub` 追到 [用户与部门模型](../backend/app/db/models.py)，再看 [授权服务](../backend/app/security/authorization.py) 和 [检索范围](../backend/app/security/retrieval_scope.py)。`knowledge_bases` 表表示合同库。
- 合同、版本、处理任务和查询记录见 [合同模型](../backend/app/db/contracts.py)。表结构演变见 [合同迁移](../backend/migrations/)。原件存储见 [local.py](../backend/app/storage/local.py) 和 [objects.py](../backend/app/storage/objects.py)。
- 配置从 [应用配置](../backend/app/core/environment.py) 和 [合同配置](../backend/app/core/config.py) 进入。公开参数示例见 [部署模板](../deploy/compose/.env.example)，本机密钥与业务数据留在源码之外。

## 按改动选择验证方式

### 文档和项目设置

运行 `git diff --check`，核对相对链接、代码符号和涉及的分支。检查 [.zed/settings.json](../.zed/settings.json) 能否解析，以及过滤规则是否误伤受版本控制的文件。

### 后端

使用独立的 Python 3.12 虚拟环境。在仓库根目录运行下列 PowerShell 命令。安装依赖需要可用的软件包源。第一条 pytest 命令只跑比较样例和综合分析期间撤权两项测试。

```powershell
python -m pip install -r backend/requirements/dev.txt
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = "1"
python -B -m pytest -q -p no:cacheprovider backend/tests/api/test_contracts.py::test_company_comparison_returns_payment_and_breach_sources_with_a_private_trace backend/tests/api/test_contracts.py::test_analysis_rechecks_revocation_inside_generation
python -B -m pytest -q -m "not integration" -p no:cacheprovider
```

### 独立前端

建议使用 Node.js 24。以下命令在根目录执行，浏览器测试读取构建产物，需将 `CHROME_BIN` 设为本机 Chrome 或 Chromium 的路径。

```powershell
npm.cmd --prefix frontend ci --ignore-scripts --no-audit --no-fund
npm.cmd --prefix frontend test
npm.cmd --prefix frontend run build
$env:CHROME_BIN = "C:\Program Files\Google\Chrome\Application\chrome.exe"
npm.cmd --prefix frontend run test:browser
```

`npm run build` 包含类型检查。需要联调时，先确认隔离后端地址，再从 `frontend/` 执行 `npm run dev`。`frontend/vite.config.ts` 通过 `DOCPILOT_DEV_ORIGIN` 指定后端，默认使用 `http://127.0.0.1:28112`。浏览器测试使用模拟响应，真实登录需要另行联测。

### 集成测试和本机演示

[CI 工作流](../.github/workflows/contracts-ci.yml) 展示如何准备专用 PostgreSQL 和 RabbitMQ。只将 `CONTRACT_TEST_DATABASE_URL`、`CONTRACT_TEST_AMQP_URL` 指向隔离测试资源。混合检索另见 [联测说明](evaluation/hybrid-smoke.md) 和 [评测范围](evaluation/quality.md)。

[快速演示](../README.md#启动本机演示) 会创建 Docker 项目和数据卷，默认使用 18012、18182 和 18312。手动部署请显式选择 [合同 Compose](../deploy/compose/compose.yaml) 并按 [部署说明](deployment/README.md) 配置。保留本机已有服务及其数据，避免在根目录直接运行未指定配置的 Compose 命令。

## Zed 项目视图

[项目设置](../.zed/settings.json) 用 `file_scan_exclusions` 过滤本机临时文件、输出、依赖缓存和数据库文件。按 [Zed 设置说明](https://zed.dev/docs/reference/all-settings#file-scan-exclusions)，`"..."` 保留继承的规则。排除项会同时从项目树、文件查找和项目搜索中消失。需要在 Zed 中查阅某类文件时，可临时移除相应模式。

这些设置只改变编辑器扫描范围，不删除磁盘文件，也不改变 Git 跟踪状态。过滤规则不能替代凭据保护或提交前检查。
