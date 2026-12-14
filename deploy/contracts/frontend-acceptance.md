# DocPilot 独立前端验收记录

2026-12-14 · 分支 `codex/docpilot-frontend` · 基线 `c695f74` · 分离实现 `c2e0d07`

[功能与权限清单](../../FRONTEND_PLAN.md) · [开发与测试](../../frontend/README.md) · [切换与回退](frontend.md)

## 结论与范围

独立网页、内网 API、真实 Keycloak 登录及主要业务路径已在本机隔离环境跑通。新入口和旧版工作台在同一测试端口完成往返切换。正式 8012 未切换，未推送、合并或运行远端 CI。发布需另行批准。

所有业务写入都使用独立测试项目、端口、数据库、卷、身份域和合成资料。浏览器以测试账号登录，未使用正式身份、合同或私有绑定。未向外部模型发起请求。测试项目和既有服务共用一台 Docker 主机，期间发生了下述服务重启。

### 共享主机异常

北京时间 22:23 左右，原合同平台和通用知识库的 Milvus 各自动重启一次。合同侧日志先出现时钟偏差和租约过期。通用知识库侧未取得同期原因日志。第一次隔离混合检索也在同一时段因 Milvus 失去注册而失败。没有对原服务执行重启或替换命令，无法排除共享主机负载的影响。

复查时两个向量服务均恢复健康，8000、8001、8012 的入口容器未重启。原 481 个容器的标识及最终运行状态均与前测一致，原 360 个卷和 101 个镜像 ID 均在。上述清点无法证明服务持续可用或正式数据完整。未读正式业务表、合同原件或向量集合。再次开展高负载混合测试前建议使用独立主机，并先核对时钟与可用资源。

## 接口逐项核对

按方法和路径核对 [API 清单](../../FRONTEND_PLAN.md) 与 FastAPI 发布的 OpenAPI，合计 32 项。下表成功状态取自分阶段浏览器联调的实际响应，覆盖同分支两轮前端构建。最后一轮复测了登录、查询、复核、原件和权限等关键路径，未重复执行每一个写操作。`202` 表示已受理，另从任务和发布状态判断处理结果。

匿名列为最终网关上逐项实测的未登录请求，使用空请求体及不存在的示例 ID。`401` 表示认证拦截。登录后的权限隔离另行核对。

| 编号 | 方法和路径 | 实测操作 | 成功 | 匿名 |
| --- | --- | --- | ---: | ---: |
| D01 | `GET /api/contract-libraries` | 读取可见库与当前权限 | 200 | 401 |
| D02 | `GET /api/contracts` | 分页查询与条件筛选 | 200 | 401 |
| D03 | `POST /api/contracts` | 建档 | 201 | 401 |
| D04 | `GET /api/contracts/{contract_id}` | 读取档案及当前和历史版本 | 200 | 401 |
| D05 | `PATCH /api/contracts/{contract_id}` | 修改档案 | 200 | 401 |
| D06 | `POST /api/contracts/{contract_id}/versions` | 上传合成 PDF 或 DOCX，异步处理 | 202 | 401 |
| D07 | `PATCH /api/contracts/{contract_id}/versions/{version_id}/fields` | 更新版本字段 | 200 | 401 |
| D08 | `GET /api/contracts/{contract_id}/versions/{version_id}/file` | 按授权读取原件 | 200 | 401 |
| D09 | `GET /api/contracts/{contract_id}/version-diff` | 比较同档案两个已发布版本 | 200 | 401 |
| R01 | `GET /api/contracts/{contract_id}/versions/{version_id}/structured` | 读取字段和条款候选及依据 | 200 | 401 |
| R02 | `POST /api/contracts/{contract_id}/versions/{version_id}/structured/reviews` | 提交字段复核 | 200 | 401 |
| R03 | `POST /api/contracts/{contract_id}/versions/{version_id}/structured/clauses` | 提交条款复核 | 200 | 401 |
| R04 | `GET /api/contracts/{contract_id}/versions/{version_id}/ocr-review` | 读取待复核扫描页 | 200 | 401 |
| R05 | `POST /api/contracts/{contract_id}/versions/{version_id}/ocr-review` | 逐页确认后提交 OCR | 202 | 401 |
| R06 | `GET /api/contracts/{contract_id}/versions/{version_id}/chunks` | 读取版本片段 | 200 | 401 |
| R07 | `GET /api/contracts/{contract_id}/amendments` | 查询补充协议关联 | 200 | 401 |
| R08 | `POST /api/contracts/{contract_id}/amendments` | 关联两份合同与片段 | 201 | 401 |
| R09 | `DELETE /api/contracts/{contract_id}/amendments/{link_id}` | 解除关联并保留档案 | 204 | 401 |
| Q01 | `POST /api/contracts/analyze` | 分析、限定范围追问 | 200 | 401 |
| Q02 | `POST /api/contracts/compare` | 条款对比 | 200 | 401 |
| Q03 | `POST /api/contracts/full-text` | 精确查找原文 | 200 | 401 |
| Q04 | `GET /api/contracts/{contract_id}/versions/{version_id}/context/{chunk_id}` | 读取命中片段及相邻上下文 | 200 | 401 |
| Q05 | `GET /api/contract-query-traces` | 本人记录列表 | 200 | 401 |
| Q06 | `GET /api/contract-query-traces/{trace_id}` | 读取记录和原范围 | 200 | 401 |
| Q07 | `GET /api/contract-query-traces/{trace_id}/review` | 回看历史证据与步骤 | 200 | 401 |
| T01 | `GET /api/contract-tasks` | 查询任务列表 | 200 | 401 |
| T02 | `GET /api/contract-tasks/{task_id}` | 读取阶段、状态和尝试记录 | 200 | 401 |
| T03 | `POST /api/contract-tasks/{task_id}/retry` | 重新排队失败任务 | 202 | 401 |
| A01 | `GET /api/contract-audit` | 合同操作审计 | 200 | 401 |
| A02 | `GET /api/contract-libraries/{library_id}/access` | 用户与部门权限 | 200 | 401 |
| A03 | `PUT /api/contract-libraries/{library_id}/access` | 变更并撤销直接授权 | 200 | 401 |
| A04 | `GET /api/contract-libraries/{library_id}/access-audit` | 授权变化记录 | 200 | 401 |

### 登录、授权与数据边界

- 独立 Caddy 入口和 Vite 开发代理均通过真实 Keycloak 授权码与 PKCE 登录。核对回调清理、正常退出及公开运行配置。仅在测试浏览器内把时间置于令牌到期前约 38 秒，验证真实刷新，未调整宿主机时钟。
- 直接用户授权先赋予编辑再撤回，核对继承的只读权限仍有效。部门授权从无到只读再撤回。另对受限库撤销授权，已打开页面再次读取原件返回 `404` 并清掉过期内容。
- 使用另一租户的有效登录，档案、原件、结构化数据、片段、上下文、历史详情和历史回看共 7 个越权请求均返回 `404`。
- 主题解析与模型归纳分别授权，默认关闭。四种组合、追问和失败后不复用授权等行为用浏览器替身和单元测试验证。真实联调只用关闭外部调用的配置。没有验证真实 Qwen 服务可用性或生成质量。

### 合成资料与业务结果

1. 在验收租户建档并上传 PDF、DOCX、扫描件和故意留空的 DOCX。扫描件逐页核对后发布。空文件解析失败，重试收到 `202`，因原件仍无有效内容而再次失败。确认任务保留尝试记录。
2. 单独的展示租户含 7 份档案、8 个版本。询问“找出与明川科技有限公司签订的所有合同，比较付款期限和违约责任”得到 3 份合同、8 条引用。较短的“比较明川科技有限公司的付款期限和违约责任”未限定主体，核对结果范围或在高级筛选中填写主体全称更可靠。
3. 在上述结果中追问自动续约，复核前无符合条件的合同。对照生产设备采购合同 V2 第 2 页确认原始提取，重查得到 1 份合同、2 条引用。可回看原版本、范围和证据。
4. 合同类型为采购、主体为明川科技有限公司、最低金额 510000、币种 CNY、到期范围为 2027 年全年时，仅命中生产材料采购合同。另按采购类型汇总，3 份合计人民币 140 万元。
5. 指定生产设备采购合同查询上一版本变化。V1 和 V2 付款期限分别为 30 天和 45 天，两处引用均可回到原文。PDF 可定位第 2 页，DOCX 可按表格文字“演示园区南区”命中并高亮。对照上传文件核验原件响应字节。

## 自动化与部署验证

| 检查 | 结果与边界 |
| --- | --- |
| 工程 | `npm run build` 通过 TypeScript 严格检查和 Vite 构建，26 项前端单元测试通过。前端运行阶段由 Caddy 提供静态资源 |
| 浏览器 | [主流程](../../frontend/tests/browser.mjs)和[操作流程](../../frontend/tests/operations.mjs)在 Chrome 中使用请求替身检查 7 个视图各 15 档宽度，从 320 到 1540 像素。另在本机真实服务以 1440 × 900、390 × 844 视口检查和截图。未用实体手机 |
| 后端 | 最后一轮离线回归通过 300 项，排除 1 项集成测试。另在隔离 PostgreSQL 和 RabbitMQ 上单独通过该集成测试。冻结评测使用的 PDF 字节保持，新增演示文件采用浏览器能显示的间接内容流 |
| 网关与镜像 | 分别构建 API、前端和旧版应用。网关校验覆盖首页、资源缓存、配置、就绪状态、安全头、未知路径与旧资源隔离。API 不对宿主机发布端口。实际登录、文件和查询流量走同源网关 |
| Compose | 校验本地身份与缓存、混合检索替身、本地模型等配置组合及启动器双镜像准备。实际运行词法演示和独立混合检索环境。未逐个启动所有可选监控与真实模型组合 |
| 持续集成 | 已更新[工作流](../../.github/workflows/contracts-ci.yml)。本地执行对应检查，未触发 GitHub Actions |

### 向量检索复验

首次混合检索测试失败情况见上。第二次使用全新隔离项目，在本机专用覆盖中将 Milvus 注册租约从 15 秒延至 120 秒，限制并发并设置 `GOMEMLIMIT=380MiB`。未将这些测试参数写入仓库部署配置或应用到原服务。结果只代表该隔离条件，默认租约在本机重负载下的稳定性未确认。

通过真实 Milvus、同源网关与本地确定性模型替身完成了以下检查。

- 6 个既有合成版本对应 12 条范围内向量。重复补建、限定范围的丢失恢复、融合排序和重排验证通过，当前版本和原 PDF 字节保持。
- 另发布 4 个续约资料版本，得到 13 条范围内向量。当前和历史版本证据、PDF 下载及跨租户拒绝均通过。
- 两套混合测试服务均已停止，测试卷保留。日常展示环境只使用词法检索。

## 回退演练

| 用途 | 本机镜像 ID 前 12 位 |
| --- | --- |
| 原版工作台和 API，按 `c695f74` 构建 | `c7d57897eb83` |
| 分离后的 API | `016b3b87ed33` |
| 首轮前端 | `c900f4e395a0` |
| 最终前端 | `065b29ad92c7` |

在隔离的回环端口 28112 停止新入口，用额外的旧版 API 服务接管该端口，连接同一隔离数据库并只读挂载测试原件。验证旧工作台可登录、读取已有档案及退出后，停用旧版并恢复独立前端，再次检查网关和登录。演练前后，选定 17 张表的 139 行和 8 份原件校验值一致。上述统计早于额外创建的展示租户，不能用作正式平台基线。未回滚 SQL、重新建库或覆盖卷。

正式部署仍需先核实实际 Compose 组合、身份回调、镜像及备份，并在独立主机复核混合检索稳定性。参见[切换与回退](frontend.md)。现有功能边界见[接口缺口与产品取舍](../../FRONTEND_PLAN.md#5-接口缺口与产品取舍)。
