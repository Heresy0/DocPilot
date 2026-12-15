# DocPilot 设计评审

> 这是前端分离前的交互原型，使用合成数据。运行中的工作台请从[前端工程](../../../frontend/README.md)进入。

[打开交互原型](index.html) · [手机交互预览](mobile.html) · [桌面与手机截图对照](review.html) · [实施方案与 32 项接口清单](../../../FRONTEND_PLAN.md)

第一阶段原型只使用本地合成资料，不请求业务接口、Keycloak 或模型。所有更改只存在于当前页，刷新恢复初始样例。请勿输入真实合同或账号信息。

## 打开方式

保留本目录结构，直接用 Chrome 或 Edge 打开 `index.html`、`mobile.html` 或 `review.html`。三个页面都能从本地文件运行，无需安装依赖。手机预览在桌面使用 390 px 宽的交互视窗，实际手机按屏幕宽度显示。评审页支持左右方向键切换、打开原尺寸图片和跳转原型。

也可以在仓库根目录运行 `node docs/design/prototype/serve.cjs`，访问[本机预览](http://127.0.0.1:18742/)或[截图对照](http://127.0.0.1:18742/review.html)。这个可选进程只在回环地址 18742 提供列出的静态文件，不代理 API，不提供仓库目录。启动时将文件载入内存，改动后直接打开本地文件即可看到最新版。在前台运行时按 Ctrl+C 停止。

## 建议体验路径

| 界面 | 可以试什么 | 桌面截图 | 手机截图 |
| --- | --- | --- | --- |
| [智能分析](index.html#home) | 切换三种模式、指定合同和筛选。选择精确原文后输入“发票” | [首页](shots/desktop-home.png) | [首页](shots/mobile-home.png) |
| [模型授权](index.html#consent) | 单独勾选一项并确认，修改问题后再打开，检查两项均已清除 | [默认关闭](shots/desktop-consent.png) | [默认关闭](shots/mobile-consent.png) |
| [分析结果](index.html#result) | 比较三份合同，查看不同起算条件和缺证项，追问“续约和解除条件呢？”后返回上一轮 | [三栏](shots/desktop-result.png) | [逐份对照](shots/mobile-result.png) |
| [原文证据](index.html#evidence) | 引用 1 对应 PDF 第 4 页，引用 3 对应 DOCX 第 18 段。可切换、收起、展开、下载合成文本摘录 | [右栏](shots/desktop-result.png) | [证据抽屉](shots/mobile-evidence.png) |
| [合同档案](index.html#archive) | 按完整编号 HT-2026-0128 查询、跨页多选比较，或选择综合合同库核对只读入口 | [列表](shots/desktop-archive.png) | [列表](shots/mobile-archive.png) |
| [合同详情](index.html#detail) | 查看不同版本、结构化字段、补充协议，限定单个历史版本后查询付款期限 | [详情抽屉](shots/desktop-detail.png) | [详情页](shots/mobile-detail.png) |
| [版本差异](index.html#versions) | 核对同一条款在 V2 与 V3 中由 45 个自然日变为 30 个自然日 | [版本对照](shots/desktop-versions.png) | [版本对照](shots/mobile-versions.png) |
| [任务中心](index.html#tasks) | 按状态筛选，展开失败记录，演示重试。打开 OCR 复核，修改识别文本并确认 | [任务](shots/desktop-tasks.png) | [任务](shots/mobile-tasks.png) |

还可打开[最近分析](index.html#history)查看记录、按原版本追问，或进入[系统管理](index.html#admin)查看权限与审计布局。

## 原型边界

- 仅按预设主题展示合成条款，精确原文只查样例引文，合计仅用样例金额。查询过程为明确标注的流程示意。没有真实模型、全文索引、后台任务或合同判断。
- 演示建档只用一份预设资料，上传只切换 PDF / DOCX 样例，不访问本机文件。OCR、字段复核、版本差异均用固定样例。下载只生成当前摘录的 txt 文件。账号、权限和审计为只读设计预览。
- 正式登录、真实合同文件、后端接入、完整表单及权限写入留给设计确认后的阶段。现有合同服务的代码和部署入口保持原样。
- 从 `sopilot-final@67e28b1` 的 `backend/app/static` 读取折带图形、线性 SVG 和原版 Noto Sans SC 可变字体，保留 [SIL Open Font License 1.1](assets/FONT-OFL.txt)。

## 检查与复现

2026-12-14 在本机 Chrome 158、Playwright Core 1.62.1 上检查了 7 个视图和 27 档宽度（320–1920 px），共 189 组。另测引用与高亮、合成下载、逐次授权、精确原文、筛选、历史追问、跨页比较、版本差异、只读入口、模拟建档、OCR、失败重试、手机导航、截图尺寸和评审页链接。截图是桌面 1440 × 900 和手机视口 390 × 844 的浏览器实际输出，未做实体手机或生产环境验收。

`check.cjs` 与[前端浏览器用例](../../../frontend/tests/browser.mjs)共用 Node、`playwright-core` 和 `CHROME_BIN`。在仓库根目录安装前端依赖后，可在 PowerShell 设置 `$env:NODE_PATH = (Resolve-Path frontend/node_modules).Path`。运行 `node docs/design/prototype/check.cjs` 检查，不启动服务。加 `--capture` 会重新生成 `shots/` 下的 15 张截图。加 `--quick` 仅运行关键交互。此测试脚本不进入正式前端。
