# DocPilot 前端

[功能和权限对照](../docs/design/frontend.md) · [部署与回退](../docs/deployment/frontend.md) · [隔离验收](../docs/evaluation/frontend-acceptance.md)

网页使用原生 HTML、CSS、TypeScript、ES Modules、Fetch 和 SVG。Vite 负责开发服务器与构建，浏览器运行编译后的 JavaScript。运行镜像只有 Caddy、网页及启动配置。前端和后端可分别构建，部署时共享浏览器入口。

## 本地开发

建议用 Node.js 24 和 npm。先准备[独立合同演示](../docs/deployment/README.md)，使用专门的数据库、身份域和合成合同。以下示例以该演示的默认端口 18012 为后端入口。命令在仓库根目录的 PowerShell 中执行。

```powershell
npm.cmd --prefix frontend ci --ignore-scripts --no-audit --no-fund
$env:DOCPILOT_DEV_ORIGIN = "http://127.0.0.1:18012"
npm.cmd --prefix frontend run dev
```

- 在这套开发身份域的公开客户端中，为开发服务器额外登记登录与退出回调 `http://127.0.0.1:5173/` 及 Web Origin `http://127.0.0.1:5173`。保留原演示入口。登录、换码、退出均直连运行配置返回的 issuer。
- 打开 [Vite 开发页](http://127.0.0.1:5173/)。Vite 只监听回环，端口被占时会停止。`/api/` 和 `/ui/config` 经开发代理转发。未设变量时指向 `http://127.0.0.1:28112`，没有后端时页面显示配置读取失败。
- [开发配置](vite.config.ts)限制代理到 `http://127.0.0.1` 的显式端口，并拒绝 8000、8001、8012 和自身端口。仅使用隔离实例。项目不加载仓库根目录的 .env。不要在 Vite 变量中放置密钥。
- 按 Ctrl+C 停止开发服务器。Linux 和 macOS 使用 `npm`，环境变量用 `export` 设置。

## 测试与构建

```powershell
npm.cmd --prefix frontend run typecheck
npm.cmd --prefix frontend test
npm.cmd --prefix frontend run build
$env:CHROME_BIN = "C:\Program Files\Google\Chrome\Application\chrome.exe"
npm.cmd --prefix frontend run test:browser
```

`build` 已包含类型检查。`test:browser` 使用 `playwright-core` 和本机安装的 Chrome 或 Chromium 读取 `dist/`，拦截所有网络请求。它只访问测试夹具，不启动开发服务器，也不需要真实登录凭据。真实服务验收另见[验证记录](../docs/evaluation/frontend-acceptance.md)。`dist/` 和 `node_modules/` 不提交。运行正式页面需要 HTTP 服务、运行时配置和身份服务。

## 代码入口

| 目录 | 责任 |
| --- | --- |
| [main.ts](src/main.ts) 和 [layouts](src/layouts/) | 读取配置、处理回调，按合同库权限组装导航和页面 |
| [auth](src/auth/) 和 [api](src/api/) | PKCE、令牌轮换、退出、同源请求、错误与超时 |
| [components](src/components/) | 转义文本、绑定事件、模态框、表单、原件和上下文 |
| [pages/analysis](src/pages/analysis/) | 范围、筛选、单次授权、分析和历史版本证据 |
| [pages/archive](src/pages/archive/) | 档案、上传、版本对比、OCR、字段与条款复核、补充协议 |
| [任务](src/pages/tasks.ts)、[历史](src/pages/history.ts)、[管理](src/pages/admin.ts) | 处理记录、追问、用户和部门授权及审计 |
| [types](src/types/)、[utils](src/utils/)、[styles](src/styles/) | 契约、校验、视觉和断点 |

## 维护约定

- 首次登录回调消费一次 PKCE 临时状态。令牌只驻留内存。刷新页面需要重新进入登录流程，已有身份会话可用时由 Keycloak 完成单点登录。
- 嵌入模板的数据一律按文本转义。只有本地编写的模板和图标构造标记。对话框、页面、会话各自取消所属请求，旧响应不可在新页面绘制。关闭原件时回收 Blob URL。
- 权限由 API 最终裁定。403 或 404 清除当前视图和最近记录，重新加载后按最新权限显示。历史追问绑定 trace，原件请求绑定合同和版本。下载后保存在用户设备的副本不受页面清理控制。
- 主题解析与模型归纳各自授权，授权只出现在本次提交的请求体。修改输入或切换范围即清除。翻页只可复用已识别的主题，不能重放授权。错误或停止等待后不自动重发写入、上传和查询。
- 新增契约时同步维护 [32 项功能清单](../docs/design/frontend.md)、类型、浏览器夹具和[路由测试](../backend/tests/api/test_boundary.py)。模拟资料和截图位于 [docs/design/prototype](../docs/design/prototype/) 或测试目录，不会打入运行镜像。

本地字体 Noto Sans SC 随 [SIL Open Font License](public/FONT-OFL.txt) 分发。灰紫折带标志沿用项目已确认的视觉资产。
