# DocPilot 开发指南

[项目首页](README.md) · [架构与阶段计划](CONTRACT_PLATFORM_V1.md) · [运行维护](deploy/contracts/operations.md) · [CI](.github/workflows/contracts-ci.yml)

## 先确认正在改哪套界面

在当前工作树根目录检查分支、未提交文件和前端入口。不同工作树可以在同一时间检出不同版本。

```powershell
git status --short --branch
git worktree list
git ls-files -- backend/app/contracts/static frontend/package.json frontend/src/main.ts
```

| 任务 | 从哪里开始 |
| --- | --- |
| 修改 FastAPI 内置工作台 | [服务路由](backend/app/contracts/main.py) 中的 `/`、`/ui/assets/{name}` 和 `/ui/config`，再读 [页面](backend/app/contracts/static/index.html)、[交互](backend/app/contracts/static/workspace.js)、[运维操作](backend/app/contracts/static/operations.js) 和 [样式](backend/app/contracts/static/workspace.css) |
| 排查内置工作台登录 | [浏览器认证](backend/app/static/auth.js)、[前端配置](backend/app/api/frontend.py) 和 [OIDC 校验](backend/app/security/oidc.py) |
| 修改独立前端 | 仅在检出 `frontend/package.json` 时适用。先读同分支的 `FRONTEND_PLAN.md`，再看 `frontend/src/main.ts`、`frontend/src/api/client.ts` 和 `frontend/src/auth/session.ts`。`design/docpilot/` 存放设计稿 |

两套源码同时存在时，从浏览器实际请求的地址、静态资源路由和部署配置确认页面来源。单独构建前端不会自动替换正在运行的工作台。

## 跟一份合同走完上传、查询和回看

以“比较长汀智能科技有限公司的付款期限和违约责任”为例。先打开 [API 测试](tests/test_contract_api.py)，搜索 `test_company_comparison_returns_payment_and_breach_sources_with_a_private_trace`。样例里，一份合同的付款期限从旧版 15 日改为 30 日，另一份只有违约条款。核对返回的两份合同，看看新版引用指向哪一页、缺少付款条款时如何表示，以及名称相似的公司和无权访问的合同如何被排除。

1. **接收请求。** [应用入口](backend/app/contracts/main.py) 的 `create_app` 注册 [合同接口](backend/app/contracts/api.py) 和 [管理接口](backend/app/contracts/administration.py)。请求字段见 [schemas.py](backend/app/contracts/schemas.py)。从 `upload` 跟踪版本、原件和处理任务。
2. **解析与发布。** 从 [消息投递](backend/app/contracts/broker.py) 进入 [DocumentWorker.run](backend/app/contracts/worker.py)，跟踪 `_parse_version` 和 `_publish`。对照 [PDF 与 DOCX 解析](backend/app/contracts/document_ingest.py) 和 [字段提取](backend/app/contracts/structured.py)。扫描页复核看 `submit_ocr_review`，字段修正看 `review_structured_field`。
3. **逐份比较。** 示例走 `POST /api/contracts/compare`。从 `compare` 进入 [查询计划](backend/app/contracts/query_plan.py)，再看 `execute_comparison` 如何确定公司、可读合同、版本和各主题的证据。检索顺序看 [search.py](backend/app/contracts/search.py)，向量和重排看 [retrieval/](backend/app/retrieval/)。
4. **核对出处。** 按返回的合同 ID、版本 ID 和片段 ID 追到 `get_context`，对照 [原文证据](backend/app/contracts/evidence.py) 核实页码和原句。历史查询从 `query_trace` 进入。查不到内容时，分别检查合同库授权、是否有已发布版本、该版本是否包含对应条款。

### 综合分析如何复用比较结果

`POST /api/contracts/analyze` 进入 [analysis.py](backend/app/contracts/analysis.py) 的 `run_analysis`。先读 `Research.execute` 中的 LangGraph 连线，再跟踪 `plan → retrieve → read → summarize → finish`。`retrieve` 复用上面的 `execute_comparison`。按条件执行补充检索、[补充协议](backend/app/contracts/amendments.py)、[版本差异](backend/app/contracts/version_diff.py) 和辅助选句。`finish` 调用 `recheck` 再核对权限、版本和复核结果。

[主题解析](backend/app/contracts/intent.py) 和 [辅助选句](backend/app/contracts/synthesis.py) 独立授权。启用 Qwen 时，`qwen_plan_consent=true` 允许在检索前发送本次问题，即使最终没有命中。`generate=true` 和 `qwen_consent=true` 同时成立才允许发送本次问题、候选原句及必要的已复核比较项。翻页复用主题，追问单独授权。详见 [分析接口与数据范围](deploy/contracts/analysis.md)。

### 权限与数据从哪里查

- 从 [身份认证](backend/app/security/oidc.py) 的 Keycloak `sub` 追到 [用户与部门模型](backend/app/db/models.py)，再看 [授权服务](backend/app/security/authorization.py) 和 [检索范围](backend/app/security/retrieval_scope.py)。`knowledge_bases` 表表示合同库。
- 合同、版本、处理任务和查询记录见 [合同模型](backend/app/contracts/models.py)。表结构演变见 [合同迁移](backend/app/contracts/migrations/)。原件存储见 [storage.py](backend/app/contracts/storage.py) 和 [objects.py](backend/app/contracts/objects.py)。
- 配置从 [应用配置](backend/app/config.py) 和 [合同配置](backend/app/contracts/config.py) 进入。公开参数示例见 [部署模板](deploy/contracts/.env.example)，本机密钥与业务数据留在源码之外。

## 按改动选择验证方式

### 文档和项目设置

运行 `git diff --check`，核对相对链接、代码符号和涉及的分支。检查 [.zed/settings.json](.zed/settings.json) 能否解析，以及过滤规则是否误伤受版本控制的文件。

### 后端与内置工作台

使用独立的 Python 3.12 虚拟环境和 Node.js 22。在仓库根目录运行下列 PowerShell 命令。安装依赖需要可用的软件包源。第一条 pytest 命令只跑比较样例和综合分析期间撤权两项测试。

```powershell
python -m pip install -r requirements-dev.txt
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = "1"
python -B -m pytest -q -p no:cacheprovider tests/test_contract_api.py::test_company_comparison_returns_payment_and_breach_sources_with_a_private_trace tests/test_contract_api.py::test_analysis_rechecks_revocation_inside_generation
python -B -m pytest -q -m "not integration" -p no:cacheprovider
node --test tests/frontend/auth.test.mjs
```

### 独立前端

仅在包含独立前端的工作树运行。以 `frontend/package.json` 的 `engines` 和 `scripts` 为准。使用 Node.js 22.18 及以上的 22.x 或 24 及以上版本。浏览器测试读取构建产物，必要时通过 `CHROME_BIN` 指定 Chrome 路径。

```powershell
Set-Location frontend
npm ci
npm test
npm run build
npm run test:browser
Set-Location ..
```

`npm run build` 包含类型检查。需要联调时，先确认隔离后端地址，再从 `frontend/` 执行 `npm run dev`。`frontend/vite.config.ts` 通过 `DOCPILOT_DEV_ORIGIN` 指定后端，默认使用 `http://127.0.0.1:28112`。浏览器测试使用模拟响应，真实登录需要另行联测。

### 集成测试和本机演示

[CI 工作流](.github/workflows/contracts-ci.yml) 展示如何准备专用 PostgreSQL 和 RabbitMQ。只将 `CONTRACT_TEST_DATABASE_URL`、`CONTRACT_TEST_AMQP_URL` 指向隔离测试资源。混合检索另见 [联测说明](deploy/contracts/hybrid-smoke.md) 和 [评测范围](deploy/contracts/quality.md)。

[快速演示](README.md#启动本机演示) 会创建 Docker 项目和数据卷，默认使用 18012、18182 和 18312。手动部署请显式选择 [合同 Compose](deploy/contracts/compose.yaml) 并按 [部署说明](deploy/contracts/README.md) 配置。保留本机已有服务及其数据，避免在根目录直接运行未指定配置的 Compose 命令。

## Zed 项目视图

[项目设置](.zed/settings.json) 用 `file_scan_exclusions` 过滤本机临时文件、输出、依赖缓存和数据库文件。按 [Zed 设置说明](https://zed.dev/docs/reference/all-settings#file-scan-exclusions)，`"..."` 保留继承的规则。排除项会同时从项目树、文件查找和项目搜索中消失。需要在 Zed 中查阅某类文件时，可临时移除相应模式。

这些设置只改变编辑器扫描范围，不删除磁盘文件，也不改变 Git 跟踪状态。过滤规则不能替代凭据保护或提交前检查。
