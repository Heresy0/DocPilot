# DocPilot · 企业级合同档案管理与智能检索平台

在同一工作台里管理合同版本，按公司比较付款期限、违约责任、续约和解除条件。每个结论可以回到具体的合同、版本和原文位置。

[开发指南](docs/DEVELOPMENT.md) · [架构与五阶段清单](docs/architecture/contract-platform.md) · [脚本索引](scripts/README.md) · [从空环境部署](docs/deployment/README.md) · [运行维护](docs/deployment/operations.md) · [评测与限制](docs/evaluation/quality.md) · [持续集成](.github/workflows/contracts-ci.yml)

[原生 Web 前端](frontend/README.md)使用 Vite、TypeScript 和 HTML/CSS 独立构建。Caddy 托管静态资源，将业务请求和登录配置转发到内网 FastAPI。合同权限、版本选择和原件读取由后端校验。见 [32 项功能对照](docs/design/frontend.md)与[部署及回退](docs/deployment/frontend.md)。

数据库保留 `knowledge_bases` 等历史表名，用于标识合同库和记录授权，已有合同库无需改名或重新绑定用户。

可选的 [Qwen3.7-Flash 主题解析与选句](docs/architecture/analysis.md) 需要单独配置，两个选项均默认关闭，每次提交独立授权。解析可在检索前发送问题，选句还会发送候选原句及用于比较的已复核期限。检索和重排沿用本地配置。

## 启动本机演示

需安装 Python 3.12、Docker Engine 和 Docker Compose v2。在仓库根目录运行以下命令，首次构建需要访问镜像源和软件包源。手动部署时请指定 [deploy/compose 下的 Compose 文件](docs/deployment/README.md)，避免误用本机遗留的根目录配置。

```sh
python -m scripts.development.quickstart
```

打开[合同工作台](http://127.0.0.1:18012/)，使用生成在 `.secrets/lab-demo/login.txt` 中的演示账号。Keycloak 使用 18182，Grafana 使用 [18312](http://127.0.0.1:18312/d/contract-ops)。启动程序创建独立项目和卷，默认启用 OCR、词法检索、双队列、对象存储、缓存与监控。混合检索另需准备本机模型和 Milvus，详见[模型部署](docs/deployment/local-models.md)。

```sh
python -m scripts.development.quickstart --action status
python -m scripts.development.quickstart --action stop
python -m scripts.development.quickstart --action start
```

## 工作台

| 入口 | 可以做什么 | 说明 |
| --- | --- | --- |
| 合同档案 | 建档、上传 PDF 和 DOCX、复核 OCR、修正字段、比较版本、关联补充协议 | [版本和格式](docs/architecture/expansion.md) · [按复核条款筛选](docs/architecture/verified-terms.md) |
| 智能分析 | 登录后进入 Ask DocPilot，查找原文、跨合同对比、按币种汇总、在上次结果内追问 | [原文检索](docs/architecture/full-text.md) · [综合分析](docs/architecture/analysis.md) |
| 任务中心、最近分析与系统管理 | 查看解析和索引进度、重试失败任务、核对查询证据、查看审计、管理库权限 | [操作与恢复](docs/deployment/operations.md) |

例如，输入“找出与明川科技有限公司签订的所有合同，比较付款期限和违约责任”，检查结果范围中是否显示公司全称，再逐份核对原文。也可在高级筛选中指定合同主体。在结果页追问“其中哪些合同有自动续约条款？”时，系统只按复核通过的条款筛选。合同没有可用证据时，工作台会显示缺项。扫描页须复核后发布。智能分析中的生成选项默认关闭。

## 从哪里读源码

建议跟着一份合同走一遍“上传 → 解析 → 复核发布 → 查询 → 回看原文”。可按[开发指南](docs/DEVELOPMENT.md)中的示例运行测试，逐步核对授权、版本和证据。

| 要跟踪的操作 | 源码入口 |
| --- | --- |
| 打开工作台、发出请求 | [网页](frontend/index.html) · [浏览器交互](frontend/src/main.ts) · [Caddy](deploy/caddy/Caddyfile) · [API 入口](backend/app/main.py) |
| 验证登录、合同库权限与请求参数 | [身份验证](backend/app/security/oidc.py) · [授权](backend/app/security/authorization.py) · [接口路由](backend/app/api/router.py) |
| 上传、后台处理、提取和复核字段 | [异步任务](backend/app/workers/worker.py) · [文档解析](backend/app/documents/ingest.py) · [结构化字段](backend/app/contracts/structured.py) |
| 按公司比较付款期限与违约责任 | [分析流程](backend/app/analysis/graph.py) · [查询计划](backend/app/analysis/query_plan.py) · [可选意图解析](backend/app/analysis/intent.py) |
| 核对检索范围、版本与引用 | [合同检索](backend/app/retrieval/search.py) · [混合检索与重排](backend/app/retrieval/) · [原文证据](backend/app/analysis/evidence.py) |

## 开发与验证

在独立的 Python 3.12 虚拟环境中安装开发依赖。以下命令适用于 PowerShell，离线测试使用合成资料。

```powershell
python -m pip install -r backend/requirements/dev.txt
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = "1"
python -B -m pytest -q -m "not integration" -p no:cacheprovider
npm.cmd --prefix frontend ci --ignore-scripts --no-audit --no-fund
npm.cmd --prefix frontend run build
npm.cmd --prefix frontend test
$env:CHROME_BIN = "C:\Program Files\Google\Chrome\Application\chrome.exe"
npm.cmd --prefix frontend run test:browser
python -m scripts.development.demo tmp/demo
```

前端建议使用 Node.js 24。浏览器测试需安装 Chrome 或 Chromium，并将 `CHROME_BIN` 设为实际可执行文件。独立开发、登录回调和测试隔离见[前端说明](frontend/README.md)。运行集成测试时单独准备 PostgreSQL 和 RabbitMQ，参考 [CI 配置](.github/workflows/contracts-ci.yml)。[完整验证](docs/evaluation/quality.md)覆盖真实中间件、故障注入、混合检索和本机模型。部署凭据、真实合同、模型权重及历史归档均不随源码分发。
