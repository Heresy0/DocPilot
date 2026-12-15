# DocPilot 前后端分离与前端重构方案

2026-12-14 · 独立工程、功能迁移与隔离验收 · 基线 `main@c695f74` · 本地分支 `codex/docpilot-frontend`

[桌面交互原型](prototype/index.html) · [手机交互预览](prototype/mobile.html) · [并排查看截图](prototype/review.html) · [体验路径与验证方法](prototype/README.md)

设计已经确认。第二至五阶段的实现位于 [frontend](../../frontend/README.md)，[隔离验收记录](../evaluation/frontend-acceptance.md)与[切换及回退手册](../deployment/frontend.md)分别说明实测结果和发布操作。正式 8012 尚未切换，需单独确认。保留 8000、8001、8012、Alice 身份绑定、现有配置、数据、卷、索引及原件。仅本地分阶段提交。

## 1. 迁移基线

- [项目入口](../../README.md)、[现平台架构](../architecture/contract-platform.md)、[部署](../deployment/README.md)、[分析](../architecture/analysis.md)、[运维](../deployment/operations.md) 描述的是独立合同平台。项目旧记录中的通用知识库启动方式、端口和工作区切换不适用。这里的五阶段指前端迁移，与合同平台已完成的五阶段分开跟踪。
- 基线 `c695f74` 的内嵌工作台由 `backend/app/contracts/static/` 的 HTML、CSS、workspace.js、operations.js 和共享 auth.js 组成。登录先进入档案，横向切换检索、任务与记录。旧资源随基线提交保留，分离版改由 [Caddy](../../deploy/caddy/Caddyfile) 托管构建结果，登录进入智能分析。
- [服务入口](../../backend/app/main.py)继续提供公开配置和业务路由。浏览器按[公开配置](../../backend/app/api/frontend.py)完成 [OIDC 登录](../../frontend/src/auth/session.ts)。仅从标签 `sopilot-final` 指向的 `67e28b1` 读取设计资源，不切换标签或恢复历史应用。
- 业务依据为 [路由汇总](../../backend/app/api/router.py)、[schemas.py](../../backend/app/contracts/schemas.py)、[分析图](../../backend/app/analysis/graph.py)、[terms.py](../../backend/app/contracts/terms.py)、[amendments.py](../../backend/app/contracts/amendments.py)、[administration.py](../../backend/app/api/administration.py)、[grants.py](../../backend/app/api/grants.py)。下表核对了 32 个业务路由。清单编号与第 8 节的验收记录对应。[测试](../../backend/tests/api/test_boundary.py)将清单与后端 OpenAPI 的请求方法、路径逐一比对。

## 2. 用户路径与界面约定

| 原入口 | 新入口 | 主要行为 |
| --- | --- | --- |
| 登录页、顶栏账号 | 企业账号登录、侧栏底部账号 | 企业登录成功后进入智能分析。空权限时展示账号、退出、说明，不展示不可操作的写入口 |
| 智能检索三种提交按钮 | 新建分析、智能分析 | 中心输入框切换智能分析、合同检索、精确原文。按需选择库、指定合同或单一历史版本、展开高级筛选与当次授权 |
| 比较结果、原文对话框 | 分析结果、右侧原文证据 | 首屏优先显示问题、范围、条款和缺项，折叠工具步骤。编号双向联动版本与片段，追问固定上一页合同 |
| 合同档案、详情和子对话框 | 合同档案、右侧详情抽屉 | 筛选、跨页选择、比较，建档后上传。查看版本、提取、复核、差异、补充协议及原件，关闭后恢复列表位置 |
| 任务与记录 → 处理任务 | 任务中心 | 按库和状态查看任务，展开阶段历史。失败走重试，扫描件走人工复核 |
| 任务与记录 → 我的查询 | 最近分析、全部记录 | 按模式、主题、时间、命中量标识，回看授权证据。仅合格的分析记录可追问 |
| 库下拉、操作记录、权限管理、授权记录 | 我的合同库、系统管理 | 库切换同步当前范围。可编辑库展示操作审计，管理员按库查看用户和部门、直接与继承授权、变更记录 |

### 视觉与交互

- 从历史 `backend/app/static/index.html` 取灰紫折带和同组线性 SVG，保留图标与页标的一致性。独立带上 Noto Sans SC 可变字体和原 [SIL OFL](prototype/assets/FONT-OFL.txt)。参考历史 `styles.css` 最后生效的简洁版、文档中心和 `app.js` 的引用预览、范围切换及过期响应处理。
- 主色 `#5753C8`，选中 `#EEEDFB`，工作区 `#F5F6F8`，侧栏 `#FAFBFC`，正文 `#253044`，边线 `#E1E5EC`，Ask DocPilot `#8B7CB5`，折带 `#B7B2DE`。仅输入框和浮层用轻阴影。标题约 34–38 px，页面标题 18–22 px，正文 14–15 px，辅助文字 12–13 px，间距以 4 px 的倍数为主。
- 保留历史约 820 px 的问答内容区和留白，按本轮要求居中 Ask DocPilot。桌面侧栏约 228 px，可折叠。阅读与证据可独立滚动。空间不足时证据改用抽屉，手机导航改用菜单，表格转逐条信息组。窄屏不裁字段、不要求横向拖动整页。
- 采用原生按钮、标签、表单、表格、对话框和可展开区域。键盘可操作，打开浮层移入焦点，Esc 关闭并返回触发处。输入法组合期间 Enter 不提交，Shift+Enter 换行。错误、缺项、异步完成使用可读文字与状态播报，不能仅依赖颜色。

## 3. 逐项迁移与权限清单

库级最低角色用“读、编、管”表示 `viewer / editor / admin`，高角色包含低角色操作。以当次服务端授权为准。读者只能看到已就绪的版本和对应任务，未发布原件和任务需要编。所有 UUID 都按租户、对象关系及当前权限重新校验，权限不足可能返回 404。路由均列出完整 HTTP 方法和路径。

### 3.1 档案与版本

| 编号 | 接口 | 角色 | 页面数据和验收点 |
| --- | --- | --- | --- |
| D01 | `GET /api/contract-libraries` | 登录 | 数组 id、name、permission。建立可用库和可写库，空列表、切库、撤权、刷新和退出清空过期选择 |
| D02 | `GET /api/contracts` | 读 | 共享筛选加完整 number、limit 1–100、offset，返回 items、total。按创建时间倒序及 ID 固定排序，保留本页全选、跨页选中、清空和批量比较 |
| D03 | `POST /api/contracts` | 编 | library_id、number、title、kind。201 后进详情，可继续上传，编号冲突保留表单。上传失败不重复建档 |
| D04 | `GET /api/contracts/{contract_id}` | 读 | 档案与 versions，区分 current_version_id / current_version_no 和 latest_version_no。按版本展示 filename、file_format、state、task、field_evidence、ocr_reviewed_at、时间与字段 |
| D05 | `PATCH /api/contracts/{contract_id}` | 编 | 只改标题和类型，不传库、编号或版本字段。刷新列表、详情 |
| D06 | `POST /api/contracts/{contract_id}/versions` | 编 | multipart 的 file 加 JSON 字符串 fields。PDF / DOCX，文件名最长 240，读取运行时上传上限。202 读回版本和任务，同合同同摘要可能返回已有版本 |
| D07 | `PATCH /api/contracts/{contract_id}/versions/{version_id}/fields` | 编 | 更新指定版本的已核验六字段。区分未传和显式清空，金额须配币种，到期不早于签署 |
| D08 | `GET /api/contracts/{contract_id}/versions/{version_id}/file` | 读或编 | Bearer 取 Blob，PDF 定位页码、内嵌或另开，DOCX 下载并显示文档锚点。缺失或校验失败时撤掉旧内容，不拼裸文件 URL |
| D09 | `GET /api/contracts/{contract_id}/version-diff` | 读 | 同一档案两个 ready 版本，old_version_id、new_version_id。呈现新增、移除、修改计数与前后双方引用，显示不支持或过大提示 |

共享筛选字段为 `library_id, kind, party, minimum_amount, currency, expires_from, expires_to`。主体按甲乙双方规范化精确匹配，不能承诺模糊标题搜索。最低金额要求币种，日期区间含端点。七类为采购、服务、销售、租赁、许可、保密、其他。编号 1–100 字，标题和主体 1–200 字。六字段为 `party_a, party_b, amount, currency, signed_on, expires_on`。金额非负、最多 18 位含两位小数，以十进制字符串传输，不在浏览器用浮点重算金额。币种为三个大写英文字母。

### 3.2 复核与关联

| 编号 | 接口 | 角色 | 页面数据和验收点 |
| --- | --- | --- | --- |
| R01 | `GET /api/contracts/{contract_id}/versions/{version_id}/structured` | 读 | ready 版本显示抽取版本、八类字段、条款、来源、线索、当前值、reviews、clause_reviews；候选不可直接充当核实值 |
| R02 | `POST /api/contracts/{contract_id}/versions/{version_id}/structured/reviews` | 编 | field、candidate_id、action。确认、驳回不带修正值，修正带 value。主体和币种线索需人工指定，历史版不能更新现行编号或类型 |
| R03 | `POST /api/contracts/{contract_id}/versions/{version_id}/structured/clauses` | 编 | candidate_id、action、previous_review 和修正时的 correction。期限及单位成对，区分阶段、比例基数、续约方式、通知期。409 重新加载，禁止盲重试 |
| R04 | `GET /api/contracts/{contract_id}/versions/{version_id}/ocr-review` | 编 | 加载待复核扫描页，对照对应页原件核对金额、日期和否定词。未处于复核阶段处理 409 |
| R05 | `POST /api/contracts/{contract_id}/versions/{version_id}/ocr-review` | 编 | 确认全部页后一次提交 pages，每项 page、text，1–20 页，单页最多 30000 字，页码不重复。202 后回到处理状态 |
| R06 | `GET /api/contracts/{contract_id}/versions/{version_id}/chunks` | 读 | 按 offset、limit 读取 ready 版本原文，双方分开分页和预览。关联前复核编号、版本和片段 |
| R07 | `GET /api/contracts/{contract_id}/amendments` | 双侧读 | 显示该档案参与的关联及两侧原文、条款主题、影响范围，分页加载，不推定优先或替代效力 |
| R08 | `POST /api/contracts/{contract_id}/amendments` | 双侧编 | 选择不同合同，提交 base_version_id、base_chunk_id、amendment_contract_id、amendment_version_id、amendment_chunk_id、topic、scope_note（1–500 字）。201 刷新，409 提示冲突 |
| R09 | `DELETE /api/contracts/{contract_id}/amendments/{link_id}` | 双侧编 | 确认后只解除关联，204 无响应体，不删除合同和原件 |

### 3.3 检索、分析与历史

| 编号 | 接口 | 角色 | 页面数据和验收点 |
| --- | --- | --- | --- |
| Q01 | `POST /api/contracts/analyze` | 读 | AnalysisRequest。呈现 scope、count、rows、trace_id、analysis；覆盖、缺项、金额、版本变化、补充协议、引用、比较、步骤与模型状态均来自返回值 |
| Q02 | `POST /api/contracts/compare` | 读 | ContractCompare。保留目录查询、单主题平铺和多主题 topics，显示 reviewed_terms、证据、摘要、适用条件、缺项与实际检索模式。与分析独立 |
| Q03 | `POST /api/contracts/full-text` | 读 | 同一请求结构，按连续字词查找，count 计片段。邻接 context 只供阅读，不计命中。无匹配提供修改范围入口 |
| Q04 | `GET /api/contracts/{contract_id}/versions/{version_id}/context/{chunk_id}` | 读 | 展开父级上下文，按 next_offset 每批最多 40 段。区分 matched 与邻段，保留 PDF 页、DOCX 段落或表格坐标 |
| Q05 | `GET /api/contract-query-traces` | 本人 | before、limit 1–50，next_before 游标，不推断隐藏总数。按 mode、topics、created_at、offset、result_count、elapsed_ms 列表 |
| Q06 | `GET /api/contract-query-traces/{trace_id}` | 本人且范围有效 | 查看授权范围内记录、合同版本、结果状态与锚点。旧记录范围不完整时可能不可用 |
| Q07 | `GET /api/contract-query-traces/{trace_id}/review` | 同上 | 重读 documents、evidence、steps。通过原合同与原版本引用打开原文，失权立即清除，合格的分析页可继续追问 |

1. 三入口共用 `question`（去空白后 1–600 字）、共享筛选、可选 `contract_ids`（1–100 个）、`version_id`（仅单合同）、`offset`。不把列表特有的 number、limit 或 UI 状态传进查询。每批至多 20 条，按 next_offset 前进并保存上一页位置。
2. 付款、违约责任、续约、解除允许联合查询。金额分币种显示全范围合计和缺失数，不能把当页小计当成全量。条款覆盖和引用针对本页，缺证与无此义务分开。期限跨单位、付款阶段或起算条件时避免擅自比较。只有服务端确认的条款进入精确筛选。
3. 证据用返回的 citation 编号关联 contract_id、version_id、chunk_id 及页码或锚点。原文以文本节点展示，仅标记真实命中。结论和引文均不从关键词拼写。步骤折叠展示服务端记录的 tool、来源和累计耗时，不模拟推理、进度或置信度。
4. 非空分析结果页追问用新问题与 `previous_trace_id`，重新校验原用户、授权、上页合同和版本，不得扩大范围。显式历史版保持固定。版本已变返回 409，用户重新分析；撤权或引用不可用返回 404，不回退到当前版本。翻页与追问是两条路径。

### 3.4 任务、操作和授权

| 编号 | 接口 | 角色 | 页面数据和验收点 |
| --- | --- | --- | --- |
| T01 | `GET /api/contract-tasks` | 读或编 | library_id、contract_id、status、offset、limit。显示版本、阶段、状态、attempts、last_error、retryable、runs 各次开始和结束时间 |
| T02 | `GET /api/contract-tasks/{task_id}` | 读或编 | 指定任务短时刷新；离开详情、终态、待复核、切库、退出时停止。区分 parse、index、ready 和待复核 |
| T03 | `POST /api/contract-tasks/{task_id}/retry` | 编 | 只允许失败任务，禁重复提交。202 重新排队，409 刷新状态。待复核跳到 R04，失败新版本不替代原生效版 |
| A01 | `GET /api/contract-audit` | 编 | 按 library_id、contract_id 分页，展示 action、actor、版本与时间；编辑者也可以查看，不限管理员 |
| A02 | `GET /api/contract-libraries/{library_id}/access` | 管 | subject_kind 为 user 或 department，search 最多 80 字。显示直接 permission、departments、visibility、本人标识和 effective |
| A03 | `PUT /api/contract-libraries/{library_id}/access` | 管 | 确认后提交 subject_kind、subject_id、previous、permission；null 撤销直接授权。保护本人管理权，409 禁止覆盖，成功重读有效权限 |
| A04 | `GET /api/contract-libraries/{library_id}/access-audit` | 管 | 分页核对授权人、对象、类型、时间、previous 到 permission。与档案操作记录分开 |

任务状态为 queued、running、awaiting_review、succeeded、failed。任务与审计列表按 next_offset 翻页，limit 1–50。管理页每次切换库先重新核定角色，撤销直接权限后仍可能保留部门或公司授权。

## 4. 分离方案与不可破坏的边界

```text
浏览器 ── 同源 Caddy（默认回环 8012）
            ├─ / 和带哈希的静态资源 → 独立前端镜像内的 Vite dist
            └─ /api/*、/ui/config → 内网 FastAPI
浏览器 ── 公开 issuer 的授权、令牌、退出端点 → Keycloak
```

- `frontend/` 使用 Vite + 严格 TypeScript + HTML/CSS + ES Modules + Fetch + SVG，不引入框架。用 `src/api` 处理请求与响应校验，`auth` 管理会话，`layouts`/ `components` 管理壳和公共控件，`pages` 按分析、档案、任务、历史、管理拆分，`types`、`styles` 和 `utils` 只提取共享内容。原型的样本与模拟逻辑不进入正式包。
- Vite 仅代理到隔离回环地址，使用独立测试 realm、client、回调和 Web Origins。部署采用 Node 多阶段构建，Caddy 镜像只含静态产物和配置。保留路径、请求头、multipart、响应码、文件流与下载头，API 和资源不存在时不能回退到 HTML。网关和 API 上传限制兼容 multipart 额外 64 KiB。网关透传 `/health/ready`，依赖详情和指标保留在内部。
- **配置和响应头**。`GET /ui/config` 继续由 FastAPI 返回 issuer、client_id、max_upload_bytes、base_path、workspaces、analysis_provider，不嵌入密钥。HTML 与配置 no-store，API private, no-store，哈希资产才长缓存。按部署校验 issuer 的协议与主机，网关 HTML 的 CSP 只允许同源脚本、样式、字体，connect-src 额外允许精确 issuer 源，img-src 允许同源和 data，frame-src 允许 blob，base-uri 和 frame-ancestors 为 none，form-action 同源。保留 no-referrer、nosniff，不放宽跨域。
- **身份**。授权码 + PKCE S256，随机 state 和 verifier 按 base_path 写入短期 sessionStorage，10 分钟内一次消费。先移除回调参数，再核对 state、有效期、可选 iss。令牌只在内存，展示用声明不能授权。到期前 45 秒内并发复用一次刷新，保留令牌轮换。退出先清本地状态再用 id_token_hint 回到本前缀，刷新或旧请求不得恢复已结束会话。保留既有 issuer、受众、JWKS 服务端验证与绑定。
- **请求与错误**。GET 与令牌交换沿用 20 秒，配置 15 秒，POST 和下载 60 秒作为迁移基线。以会话代次、请求序号和 AbortController 防串页。401 清会话，403 提示绑定或权限，404 统一不可用并清敏感内容，409 重取后再确认，413 提醒上限，422 就地纠错，429 和 5xx 说明稍后重试。写入、上传和可能涉及模型的请求不自动重放。切换原件、关闭浮层、撤权或退出都清 iframe、摘录和对象 URL。问题、原文和令牌不进入地址、日志或持久缓存。
- **模型授权**。仅当 `analysis_provider=qwen` 时展示两项独立、默认关闭、仅对本次提交有效的授权。主题解析只设 `qwen_plan_consent=true`，检索前会发送本次问题，即使零命中。模型归纳同时设 `generate=true` 和 `qwen_consent=true`，明确说明会发送问题、候选原句、编号、可比的已复核期限等，可能涉及名称和金额。两项不能联动。其他提供方按配置区分本机选句与不可用。提交前快照后立即清除授权，输入、范围、模式更改、追问、失败重试、历史回看和重进页面均不得继承。
- **翻页与降级**。仅首次 plan 来源为 qwen 时，把首次 trace_id 作为 page_plan_id 复用主题；翻页不携带授权、不请求生成。保留规则回退、无法识别、模型未启用、未授权、超限、拒绝和已核验等返回状态。对比入口本地解析不代表后端所有推理关闭，既有可选摘要、向量化和重排也要核查。隔离验收禁用外部提供方，使用合成资料和本机替身，任何外部模型调用需另行授权。

## 5. 接口缺口与产品取舍

| 需求 | 当前限制 | 建议 |
| --- | --- | --- |
| 完整历史问题与回答 | 追踪保存问题指纹、步骤、范围和证据位置，不保存原问题和整段回答 | 持久历史按主题、时间和模式显示，重新授权读取证据。若需保存正文，先确定留存、删除、加密和撤权规则再评估接口 |
| 全库自选排序、标题模糊搜索 | 列表仅固定创建倒序，编号和主体为精确条件，列表也未返回文件格式或每条任务状态 | 先保留服务端顺序、分页和精确筛选。需要时单独设计带稳定次序的排序白名单和搜索参数，避免本页排序冒充全库排序或逐行请求详情 |
| 合同库生命周期、用户或部门增删 | 当前提供可见库与直接授权、继承及审计，无建库、改名、删库或身份目录写接口 | 只做库选择和授权。资源开通与身份管理留在已有运维流程 |
| 任务百分比、进度推送、按阶段筛选 | 有状态、阶段和执行历史，无实时百分比、推送、阶段过滤参数 | 展示真实阶段和按状态筛选，限定刷新。若后续需要百分比，先定义可靠的总量与采集语义 |
| 自动版本差异、字形级高亮 | 已支持指定版本对比和分析查询上一发布版，无持续预计算、PDF 字形坐标或 DOCX 在线排版服务 | 按需取差异，片段高亮、PDF 页码和 DOCX 锚点定位，提供授权原件下载。若需字形级定位再评估解析产物 |
| 自由对话、多库任意组合 | 仅支持受限的合同查询、上一分析页限定追问，library_id 为单库 | 全部可读、单库、指定合同、单历史版本四种范围。其他问题明确告知限制，不扩大业务或更改检索逻辑 |

## 6. 阶段与验收条件

| 阶段 | 交付和依赖 | 退出条件 |
| --- | --- | --- |
| 一 · 原型 | 本方案、合成原型、桌面与手机截图、浏览器检查 | 首页、结果证据、档案、详情和任务中心设计已确认 |
| 二 · 工程与认证 | 搭建 frontend、类型与组件、运行时配置、开发代理、登录退出、加载与错误状态 | 严格类型检查、配置失败、PKCE、并发刷新、401、退出竞态和空权限测试通过 |
| 三 · 核心路径 | D01–D09、Q01–Q04，档案版本、检索分析、原件和追问 | 合成 PDF 和 DOCX 贯通，逐条核验引用、缺项、分页、版本、金额口径及授权矩阵 |
| 四 · 完整迁移 | R01–R09、T01–T03、Q05–Q07、A01–A04，补齐可访问性与错误路径 | 按 32 项清单逐项记录正反例。复核冲突、失败恢复、部门继承、撤权及跨租户拒绝通过 |
| 五 · 隔离验收与切换准备 | 独立前端镜像、Caddy、Compose、CI、回退手册；保留现行前端可回退版本后才清理旧资源 | 隔离环境全量测试、双版本回退演练与证据齐全，另行确认后才可切换 8012 |

- [CI](../../.github/workflows/contracts-ci.yml) 已增加前端路径触发、锁文件安装、类型检查、单测、构建、浏览器端到端与网关校验。[认证用例](../../frontend/tests/auth.test.mjs)和[15 档宽度检查](../../frontend/tests/browser.mjs)现使用独立工程。保留 Python 离线和 PostgreSQL、RabbitMQ 集成测试、词法与 Milvus 替身冒烟。
- 在全新项目名、端口、网络、数据库、向量集合、对象命名空间、卷及 Keycloak 域中验证登录、回调、退出、真实上传到发布、OCR、失败重试、索引、历史原件、证据撤权和跨租户访问。验证授权全关、分别开启、同时开启、翻页、追问、回退、失败与超时均无授权重放。仅用合成文件和本地替身，不接触正式数据。
- 发布前记录旧前端及 API 镜像摘要、Compose 组合、配置和健康基线，演练同一套 API 契约下旧入口恢复。新入口异常时恢复原入口、镜像与端口映射，不自动回滚 SQL、重建索引或覆盖卷。不得把隔离验收当作正式发布批准。

## 7. 第一阶段交付记录

| 内容 | 2026-12-14 检查结果 |
| --- | --- |
| Git 基线 | 本地和远端 main 为 `c695f74`。在独立分支提交初版方案 `46d694f` 和交互原型 `7d4bc3d`。历史标签只读，字体和许可证与标签的字节一致 |
| 迁移清单 | 从四个业务路由文件提取 HTTP 方法和含前缀的路径，与第 3 节 32 项比对，无缺项或重复 |
| 浏览器 | Chrome 158，7 个视图 × 27 档宽度。额外复查窄屏工具栏、横屏详情和 1280 × 768 的三栏阅读。15 张截图及评审页的 16 个交互链接通过检查 |
| 交互 | 逐项授权与清空、合同筛选和多选、三种查询入口、缺证、编号与摘录、版本差异、原范围追问与上一轮、模拟建档、OCR、重试、权限展示。修正首轮 OCR 复核入口漏接的点击事件后重跑通过 |
| 原界面基线 | 既有 10 项 Node 认证测试和 15 档档案静态布局检查通过。未使用真实用户或合同，未做正式环境登录、业务接口、模型、容器或部署验收 |
| 预览隔离 | 可以直接打开本地文件。另提供回环 18742 的可选静态预览，27 个公开文件与磁盘一致，无 API 转发。该端口与未来正式入口相互独立 |

## 8. 第二至五阶段交付

| 部分 | 源码和验证 |
| --- | --- |
| 工程与认证 | [会话](../../frontend/src/auth/session.ts)、[API 封装](../../frontend/src/api/client.ts)、[布局](../../frontend/src/layouts/workspace.ts)，覆盖登录、回调、刷新、退出和失权清理 |
| 核心业务 | [分析与原文](../../frontend/src/pages/analysis/)、[档案与版本](../../frontend/src/pages/archive/)，沿用全部已发布接口及现有模型授权语义 |
| 完整迁移 | [任务中心](../../frontend/src/pages/tasks.ts)、[历史](../../frontend/src/pages/history.ts)、[系统管理](../../frontend/src/pages/admin.ts)、[复核和协议](../../frontend/src/pages/archive/)，按角色开放操作 |
| 验收与发布准备 | [逐项实测](../evaluation/frontend-acceptance.md)、[独立镜像](../../deploy/docker/Dockerfile.frontend)、[Compose](../../deploy/compose/compose.yaml)、[发布与回退](../deployment/frontend.md) |

第 5 节记录的接口缺口保持原状。历史回看按当前权限重读证据，档案保持服务端创建倒序，任务显示真实阶段。
