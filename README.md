# DocPilot

在同一份代码中开发通用知识库和合同平台。两个应用分别启动，各自维护数据库、迁移、原件、索引和访问权限。共享代码包括 [OIDC 验签](backend/app/security/oidc.py)、[浏览器登录配置](backend/app/api/frontend.py) 和 [数据库连接工厂](backend/app/db/session.py)。

| 应用 | 本机现有入口 | 代码入口 | 使用与部署 |
| --- | --- | --- | --- |
| SOPilot 通用知识库 | [8000](http://127.0.0.1:8000/) | [应用装配](backend/app/main.py) · [检索](backend/app/knowledge/retrieval_service.py) · [回答和引用](backend/app/knowledge/answer_service.py) | [部署说明](deploy/unified_workspace/README.md) |
| 合同档案管理与智能检索 | [8012](http://127.0.0.1:8012/) | [应用装配](backend/app/contracts/main.py) · [接口](backend/app/contracts/api.py) · [查询规划](backend/app/contracts/query_plan.py) · [证据检索](backend/app/contracts/search.py) | [合同平台说明与演示](CONTRACT_README.md) |

## 本地开发

在 Python 3.12 虚拟环境中，从仓库根目录执行以下 PowerShell 命令。测试时关闭插件自动加载，以免 Locust 改变测试线程行为。

```powershell
python -m pip install -r requirements-dev.txt
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = "1"
python -B -m pytest -q -m "not integration" -p no:cacheprovider
```

完整集成测试需要独立测试库、消息队列和向量服务。配置见[知识库 CI](.github/workflows/ci.yml)和[合同 CI](.github/workflows/contracts-ci.yml)。请勿向测试进程提供现有部署的数据库地址或凭据。

本地清理分支包含合同平台第三阶段候选，独立开发分支 `codex/contract-platform` 及其工作树仍然保留。运行 `python -m scripts.contract_quickstart` 可建立[隔离演示](http://127.0.0.1:18012/)。新功能的可选配置见 [Compose 扩展](deploy/contracts/compose.options.yaml) 和[智能分析说明](deploy/contracts/analysis.md)。Qwen 主题解析和选句均默认关闭，每次查询分别授权。主题解析可在检索前发送问题。8012 仍运行原发布版本。

## 制造业工作区下线与合同平台回退

2026 年 12 月 13 日已移除本机 ERP、MES 专属容器、数据卷、数据库和向量集合。历史会话仍按原授权范围核验，制造业来源不再接受新评测。

8000 继续使用独立网关，8001 使用相同镜像 ID 的兼容标签和独立启动配置。8012 保留原 Keycloak 绑定和合同应用回退流程。回退合同应用无需恢复制造业服务。

旧制造业回退脚本已停用。如需查阅历史，按私有归档中的说明在独立离线环境恢复。不要用旧平台的全库备份覆盖现有通用知识库。

## 历史版本说明

以下为停用前的设计和评测记录。涉及 ERP、MES、制造业专属镜像及三工作区的部署和回退命令已经失效。

[![CI](https://github.com/Heresy0/SOPilot/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Heresy0/SOPilot/actions/workflows/ci.yml)

将工艺资料、指导书版本和 ERP/MES 执行记录接入同一问答流程的多租户平台。支持按工单及具体工序、作业卡或批次、步骤限定问题范围，分别追溯文档原文与业务字段来源，并将反馈纳入审核、样本冻结和回归验证。

统一工作台提供通用知识 `/`、ERP `/erp/` 和 MES `/mes/` 三个入口，通过 Keycloak 登录。通用知识工作区提供文档入库与检索问答。ERP 和 MES 接入工单执行记录，支持按业务上下文查找适用指导书和核验来源。部署从[统一工作台说明](deploy/unified_workspace/README.md)开始。

`main` 已合入统一工作台、Go ERPNext 适配器和告警网关，并支持多工作区 Worker 路由。启用路由后，一个 Python 索引进程和一个 Go 向量同步进程可以服务多个工作区，质量评估 Worker 按独立 profile 启用。东京使用单独的发布分支，实际部署版本以获批镜像摘要为准。 [统一工作台 PR #23](https://github.com/Heresy0/SOPilot/pull/23) · [Worker 路由 PR #26](https://github.com/Heresy0/SOPilot/pull/26) · [东京发布说明](https://github.com/Heresy0/SOPilot/blob/release/tokyo/deploy/tokyo/README.md)

项目已完成核心功能和自建环境联调。真实工厂接入、独立业务验收、完整恢复演练和生产容量验证仍待完成。已冻结的 r18 开发集记录了结构 96/100、助手非独立语义 85/100，详细保留失败题、评分口径与运行条件。 [r18 完整报告](docs/reports/manufacturing-prompt-v2-full-live-20261114-r18.md)

## 典型业务场景

- **查询执行记录**：选择工单、工序/作业卡或批次/步骤，分别查询实际开工及登记状态；缺失值保持未知，计划时间和父子实体时间不互相补齐。
- **确定作业依据**：按已审核资料和书面规则判断工单适用版本；OpenMES 支持为具体步骤审核指定指导书业务版本，保留草稿、复核、撤回及历史。
- **追溯回答来源**：指导书要求引用原文及文档版本，执行字段引用源实体、真实记录编号、字段值、修订和时间精度；作业要求不等于已经检验、签署或放行。
- **审核和回归问题**：用户主动共享反馈并允许导出后，授权审核者核对证据、冻结样本；独立预算 Worker 复读来源并验证，来源变化使旧样本失效。

## 阅读入口

| 需要了解什么 | 从哪里开始 |
| --- | --- |
| 当前验收与待完成项 | [当前验收状态](#当前验收状态)、[项目边界](#当前项目边界) |
| 最近完整百题与失败说明 | [r18完整报告](docs/reports/manufacturing-prompt-v2-full-live-20261114-r18.md)、[逐题结果](evals/manufacturing_answer_contract_full_live_v1/runs/20261114-r18/results.jsonl) |
| 工单、适用性与两类来源引用 | [制造问答与会话](docs/MANUFACTURING_QA.md)、[资料适用性审核](docs/MANUFACTURING_APPLICABILITY.md) |
| ERPNext 工单、工序及作业卡只读接入 | [ERPNext 接入](docs/ERPNEXT_INTEGRATION.md)、[质量审核与冻结](docs/ERPNEXT_QUALITY.md) |
| OpenMES 工单、批次及步骤只读接入 | [OpenMES 接入](docs/OPENMES_INTEGRATION.md) |
| 步骤指导书审核映射、批次/步骤样本冻结 | [OpenMES 审核与质量冻结](docs/OPENMES_GUIDANCE_QUALITY.md) |
| 历史实施阶段及当轮验收边界 | [分阶段进度](docs/MANUFACTURING_PHASE1_PROGRESS.md)、[OpenMES O4/O5 报告](docs/reports/openmes-guidance-quality-20261110-r1.json) |
| ERPNext 历史16题真实模型验证与未通过项 | [评分v2完整16题报告](docs/reports/erpnext-model-v2-20261110-r1.md) |
| 8000统一入口、ERP/MES及原数据保留 | [工作区静默登录及启动记录](docs/reports/workspace-silent-sso-deploy-20261205-r1.md)、[新版前端](docs/reports/frontend-workspace-deploy-20261116-r1.md)、[原统一部署](docs/reports/unified-workspace-8000-20261114-r1.md)、[旧8005/8006部署历史](docs/reports/main-isolated-demo-20261110-r1.md) |
| 恢复统一工作台 | [无凭据 Compose 模板与恢复说明](deploy/unified_workspace/README.md)，涵盖平台库、原件卷、向量和身份配置 |
| 新版前端源码与独立预览 | [页面功能、按需预览与检查范围](docs/FRONTEND_WORKSPACE.md)，已更新8000，沿用现有API |
| 异步索引、向量同步与监控 | [多工作区 Worker 路由](deploy/unified_workspace/README.md#可选的多工作区-worker-路由)、[Go 向量同步 Worker](services/vector_sync_worker_go/README.md) |
| 制造业40题黄金候选与人工审阅 | [题集说明](evals/manufacturing_gold_v1/README.md)、[逐题答案与证据](evals/manufacturing_gold_v1/REVIEW.md)；40题待审核，未执行、无新成绩 |
| 中文100题候选与隔离单次验证 | [候选与证据](evals/manufacturing_gold_100_v1/README.md)、[隔离运行说明](evals/manufacturing_gold_100_live_v1/README.md)、[本轮报告](docs/reports/manufacturing-gold100-live-20261112-r1.md)；结构89/100、助手非独立语义69/100，独立人工批准0，未全量通过 |
| 百题候选v2与单次验证 | [题目、答案与证据](evals/manufacturing_gold_100_v2/REVIEW.md)、[语料格式修订](sample_docs/manufacturing_zh_corrections_v2/README.md)、[运行与结果](evals/manufacturing_gold_100_live_v2/README.md)、[本轮报告](docs/reports/manufacturing-gold100-v2-live-20261112-r1.md)；结构96/100、助手非独立语义82/100，保留18题未全过，不与旧批次拼分 |
| 百题候选v3与当轮完整验证 | [候选与复核口径](evals/manufacturing_gold_100_v3/README.md)、[完整100题结果](evals/manufacturing_gold_100_live_v3/README.md)、[报告](docs/reports/manufacturing-gold100-v3-live-20261112-r1.md)；结构93/100、助手非独立语义78/100，22题未全过，旧成绩保留、不拼分 |
| 中文语料扩充与100题证据 | [55份中文资料](sample_docs/manufacturing_zh_expansion_v1/README.md)、[原离线验收](docs/reports/manufacturing-zh-expansion-20261112-r1.md)；当轮仅在新隔离副本发布55份/885块，未更新演示环境 |
| 历史冻结展示、部门配置及98题成绩 | [制造业演示指南](docs/MANUFACTURING_DEMO.md)、[冻结发布清单](evals/manufacturing_zh_lite_v1/demo_release.json) |
| 通用120题历史基线及评测入口 | [统一评测套件](evals/current/README.md) |
| 开发接手、源码定位和修改边界 | [AGENTS.md](AGENTS.md) |

## 系统架构

```mermaid
flowchart LR
    UI["浏览器工作台"] --> GW["Caddy 统一入口"]
    GW --> API["FastAPI 工作区：通用知识、ERP、MES"]
    KC["Keycloak / OIDC"] --> API
    API --> REDIS["Redis：限流与并发控制"]
    API --> QA["制造问答：会话绑定、适用性与步骤映射"]
    QA -->|三次来源核验| AD["ERP/MES 只读适配层"]
    AD -->|GET| ERP["独立 ERPNext"]
    AD -->|GET| MES["独立 OpenMES"]
    QA --> RAG["共享 RAG：混合检索、重排与有限修复"]
    RAG --> PG[("PostgreSQL：权限、正文、BM25与审核记录")]
    QA --> PG
    API --> PG
    RAG --> VEC[("Milvus：向量检索")]
    RAG -->|按需调用| MODEL["LLM / Embedding / Rerank"]
    RAG --> OUT["后端字段编译、两类引用与交付校验"]
    OUT --> FB["快照、反馈审核与样本冻结"]
    FB --> EW["可选的质量评估 Worker"]
    EW -. 复用问答与来源校验 .-> QA
    API --> DOC["文档解析 / OCR、适用性审核与发布"]
    DOC --> FILE[("受管原件目录")]
    DOC --> IW["Python 文档索引 Worker"]
    IW --> PG
    IW --> VEC
    PG --> VW["Go 向量同步 Worker（可选）"]
    VW --> VEC
    VW -. 指标 .-> OBS
    API -. 日志与指标 .-> OBS["Loki / Prometheus / Grafana / Alertmanager"]
```

制造问答复用通用 RAG 主流程，业务上下文和来源校验由后端提供：

1. 校验 Keycloak 身份、知识库检索范围和业务 `view` 授权，按真实父子编号读取所选对象；客户端不能提供可信型号、时间或执行状态。
2. 固定会话的工单及执行选择。ERPNext 按工单实际开工和已审核规则选版；OpenMES 按具体步骤的审核分配确定指导书版本，两种依据分别记录。
3. 现有确定性字段投影命中的问题由后端直接交付；文档问题从当前授权且已发布、复核有效的资料中检索，模型结合证据生成解释，按需规划、补查及有限修复。后端保留精确业务字段和已核验结论，统一检查引用、覆盖与业务边界。
4. 获取来源、生成前和交付前共进行三次完整核验，并复查权限、相关资料和步骤映射；发生变化中止交付，成功后保存会话、快照及审计。
5. 反馈共享、导出同意和审核权限分别检查。Worker 复读冻结记录与适用依据，同源同工单的不同工序、卡、批次或步骤不能拆入固定集和反馈集。

普通 `/api/qa` 中的文档问答不自动读取ERP/MES；已有业务上下文中命中确定性投影的字段问法由后端交付。统一入口下的各工作区隔离平台数据和来源配置。每个工作区内的租户绑定一个业务源。可选的制造共享库由 ERP 发布，MES 读取同一批已发布资料，工单自动关联和业务记录同步仍待实现。

## ERPNext / OpenMES 接入能力

| 能力 | ERPNext | OpenMES |
| --- | --- | --- |
| 业务对象 | 工单 → 工序子行 → 作业卡 | 工单 → 生产批次 → 工序步骤 |
| 实际开工 | 分别读取工单、所选工序和作业卡的登记值 | 工单级未知；批次、步骤分别读各自 `started_at` |
| 作业依据 | 工单实际开工、已审核指导书及书面变更规则 | 为确切工单/批次/步骤审核指定指导书版本及工艺编码；不按步骤名称或时间自动推定 |
| 问答与会话 | 保存具体工序、卡及来源绑定，提供各实体引用 | 保存批次、步骤及映射摘要，映射变更要求新会话，提供各实体引用 |
| 质量闭环 | 业务证据审核、冻结样本及预算 Worker | 批次/步骤证据审核、冻结样本及独立评分，支持硬零预算 Worker |
| 上游只读限制 | 专用读取账号、公司范围及固定 GET 资源 | 专用 Sanctum 令牌及只读中间件，限制固定 GET 资源；普通 Operator 角色本身不等于只读 |

已验证版本为ERPNext 16.54.0 / Frappe 16.55.2及OpenMES 0.28.0，字段语义和接口范围以这些固定版本的接入记录为准。

平台统一保留知识库权限、工厂业务范围与来源核验。步骤映射和样本批准还需知识库 `admin` 及业务 `view+review`。审核、反馈和样本写入平台数据库，连接器不向 ERP/MES 登记开工、报工或质量放行。

以下工作区地址为统一入口的本地示例，数据列来自历史部署记录。

| 工作区 | 平台入口 | 数据与版本 |
| --- | --- | --- |
| 通用知识 | [8000/](http://127.0.0.1:8000/) | 原`enterprise_knowledge`库、资料卷及历史保留 |
| ERPNext | [8000/erp/](http://127.0.0.1:8000/erp/) | 原`main_isolated_erpnext_20261110_r1`库、资料及业务授权保留 |
| OpenMES | [8000/mes/](http://127.0.0.1:8000/mes/) | 原`main_isolated_openmes_20261110_r1`库、步骤映射及历史保留 |

2026-11-17的部署记录使用前端镜像`frontend-20261117-r4`，前端源码为`c4040d2`，采用SOPilot品牌及B款工序双轨标识。该轮两个通用Worker保留原镜像，三个API各自其余167个Python文件保持原始字节，采用第二版普通文档默认提示，支持真实模型。只有网关发布回环8000，旧8005/8006 API停止并关闭自动重启，原镜像、备份与业务历史保留，8003/8004保持停止。上游使用自建ERPNext/OpenMES的只读适配。

本机统一入口的启动与回退见[2026-12-05 工作区静默登录部署记录](docs/reports/workspace-silent-sso-deploy-20261205-r1.md)。11 月 17 日的镜像及覆盖配置见[当轮部署记录](docs/reports/sopilot-welcome-deploy-20261117-r1.md)。新环境的依赖、数据与凭据要求见[可移植模板](deploy/unified_workspace/README.md)。

<details>
<summary>历史独立入口与隔离验证环境（2026-11-10至12）</summary>

以下端口、镜像和限制属于旧批次，保留用于追溯，不作为当前入口或启动方式。

| 环境 | 上游页面 | 平台工作台 | 运行业务源码及说明 |
| --- | --- | --- | --- |
| ERPNext 历史零模型候选，已停止 | 复用[18080](http://127.0.0.1:18080/) | [8005](http://127.0.0.1:8005/) | `e386bf4` 主线归档及部署专用零预算入口；独立数据库副本、Redis及原件卷。[部署与启动记录](docs/reports/main-isolated-demo-20261110-r1.md) |
| OpenMES 历史零模型候选，已停止 | 复用[18081](http://127.0.0.1:18081/) | [8006](http://127.0.0.1:8006/) | 同一主线归档及零预算入口；独立数据库副本、Redis及原件卷。[部署与启动记录](docs/reports/main-isolated-demo-20261110-r1.md) |
| 百题真实验证专用夹具 | ERP复用只读上游；MES另建克隆 | 无公开端口，使用隔离运行器 | 两个平台数据库/原件卷及专用向量集合，55份资料/885块。当轮已执行且授权关闭，不能重跑已消费批次；当轮未更新工作台。[运行说明](evals/manufacturing_gold_100_live_v1/README.md) |
| v3百题隔离夹具，另行保留 | ERP复用只读上游；MES新克隆 | 无公开端口，CLI单次运行 | 两个新平台库/Redis，原件与既有向量索引只读复用，55份/885当前块；未更新旧环境。[运行说明](evals/manufacturing_gold_100_live_v3/README.md) |
| ERPNext 更早工作台，停止保留 | [18080](http://127.0.0.1:18080/) | [8003](http://127.0.0.1:8003/) | E4后端 `2680ce0`，页面 `f6a53ca` 补丁；[历史镜像与启动记录](docs/reports/frontend-deploy-20261110-r1.md)、[质量接入](docs/ERPNEXT_QUALITY.md) |
| OpenMES 更早工作台，停止保留 | [18081](http://127.0.0.1:18081/) | [8004](http://127.0.0.1:8004/) | O4/O5后端 `609d23d`，页面 `f6a53ca` 补丁；[历史镜像与启动记录](docs/reports/frontend-deploy-20261110-r1.md)、[审核与冻结](docs/OPENMES_GUIDANCE_QUALITY.md) |

当时8005/8006使用`main-zero-model-20261110-r1`镜像及`e386bf4`归档，通过专用零预算包装器禁止模型调用；需要生成的问题会返回`503 / manufacturing_evaluation_stopped`。原8000稳定展示也已作为停止备份保留。8001/8002及各百题夹具按各自历史记录追溯，关闭的模型验证批次不得复用剩余额度。

</details>

## 当前验收状态

核心功能已实现，并有主线工程验证和本机部署记录。以下结果对应各自的源码版本、环境和验证范围。问答质量仍有开发集失败，独立业务和工厂验收仍待完成。

| 范围 | 最近已记录结果 | 证据与边界 |
| --- | --- | --- |
| 完整百题真实模型r18 | 结构96/100、助手非独立语义85/100；模型参与64/79、零模型21/21 | 必答260/274；无依据补充8题、禁止结论1题，保留15题失败。相对r14有15题改善、8道原成功题退步，不能称稳定无退步。[报告](docs/reports/manufacturing-prompt-v2-full-live-20261114-r18.md) |
| 第二版默认提示采纳 | 已作为普通文档问答正式默认，随后部署到统一工作台 | 仅替换已验证静态提示，制造提示及当轮检索/校验保持；192项相关离线回归通过。[采纳记录](docs/reports/prompt-v2-default-adoption-20261114-r1.md) |
| 多工作区 Worker | PR #26 已合入，主线 `f8b482b` 的 CI 通过 | CI 覆盖 Python 与前端测试、数据库迁移、应用镜像构建，以及 Go 向量同步 Worker 的竞态测试、`go vet` 和镜像构建。 [主线 CI](https://github.com/Heresy0/SOPilot/actions/runs/47674120314) |
| 历史主线工程验证 | PR #19、#20 的完整 CI 均通过，包含 PostgreSQL、Redis、Milvus 集成项及镜像构建 | 合并前非集成回归 2601 通过、1 项既有跳过，前端 69 通过。 [PR #19](https://github.com/Heresy0/SOPilot/pull/19) · [PR #20](https://github.com/Heresy0/SOPilot/pull/20) |
| 8000统一部署 | 33次HTTP检查、三个工作区正常登录与核心浏览器流程、各一次真实文档问答通过 | 真实问答共9次物理调用、20956 Token；三库及原件保留，ERP/MES字段快照保留三次来源校验。属于部署冒烟，不产生新百题成绩。[部署验收](docs/reports/unified-workspace-8000-20261114-r1.md) |
| 可移植Compose | 模板、5份无凭据env示例和恢复说明已合入main；离线配置检查通过 | 覆盖profile、路径、镜像覆盖、raw值及工作区隔离；未在新机器实际启动，不称完整迁移或恢复通过。[部署说明](deploy/unified_workspace/README.md) |
| 真实业务与生产交付 | 自建ERP/MES只读联调通过，真实工厂试点与独立验收待完成 | 尚未建立生产容量、未见工厂问题准确率、完整灾备恢复或真实业务改进收益承诺 |

r18分数来自已知开发集的助手非独立复核，不是项目完成百分比或生产准确率。模型、重排运行状态和生成波动均影响跨批结果，不把提升全部归因于提示。历史报告中的“当轮未部署/未合并”保留原意，后续采纳、部署和主线合并以各自记录为准。

<details>
<summary>历史模型、工程与独立环境验收记录</summary>

各批次绑定自己的题集、评分口径及代码/镜像版本，不覆盖旧成绩，不拼分；通用120题也不代表制造问答准确率。

| 范围 | 已记录结果 | 结论与证据 |
| --- | --- | --- |
| 历史v3完整100题隔离验证 | 结构93/100、助手非独立语义78/100；79道模型参与题58/79，21道零模型题20/21 | 242调用、949868已知及1109868预算Token，5次未知预留；无索引、重试补跑，不拼分，22题未全过。[完整报告](docs/reports/manufacturing-gold100-v3-live-20261112-r1.md) |
| 历史v1完整100题隔离验证 | 结构89/100、助手非独立语义69/100；82道用例内有模型调用、18道零模型 | 问答243调用、969332已知Token，3次未知预留后1065332预算Token；索引另104调用/101449 Token。无重试补跑、不拼分，未全量通过，原环境保持。[完整报告](docs/reports/manufacturing-gold100-live-20261112-r1.md) |
| 历史主线工程回归（2026-11-10） | `e386bf4` 上2406项非集成通过、1项既有跳过、98项集成排除；独立PostgreSQL M3/M4为14/12项通过 | 属于合并检查，未调用真实模型；后续 `cd5c2be` 部署记录合并另有72项定向测试及120题套件完整性通过。[阶段记录](docs/MANUFACTURING_PHASE1_PROGRESS.md)；业务约束改造时的2396项回归另见[专题报告](docs/reports/manufacturing-answer-contracts-20261110-r1.md) |
| 历史ERPNext完整16题真实模型验证，评分v2 | 自动16/16、关键6/6；助手非独立15/16、关键5/6 | 8道模型参与题自动8/8、非独立7/8，另8道为零模型题；Q007比较覆盖不足，整体未标通过。31次物理调用、121777 Token；无重试补跑、无拼分。[完整报告](docs/reports/erpnext-model-v2-20261110-r1.md) |
| 历史主线零模型部署 | 8005/8006的33项API冒烟及浏览器核心流程通过；9个新快照均三次核验 | 每套307个部署文件与归档一致，97条API观测和独立账本新增调用0；无新模型成绩。[部署验收](docs/reports/main-isolated-demo-20261110-r1.md) |
| 历史OpenMES O4/O5真实来源链路 | 71个请求、7个成功问答快照均三次核验；两次各2题零预算CLI任务通过，新增模型调用0 | 工程接入通过；问题场景有重叠，未进行真实模型质量复验。[验收说明](docs/OPENMES_GUIDANCE_QUALITY.md) |
| 历史浏览器核心流程验收 | OpenMES选择、映射、来源预览、会话恢复、反馈审核和冻结走通；新建两题确定性任务及助手非独立复核通过，新增模型调用0；ERPNext执行选择页面通过 | [首轮报告](docs/reports/browser-acceptance-20261110-r1.md)保留预算停止及页面问题；3项页面问题已修复，前端67项/API11项及五档宽度复验通过。[修复报告](docs/reports/frontend-fixes-20261110-r1.md)；已部署到8003/8004并完成实际端口冒烟，见[部署记录](docs/reports/frontend-deploy-20261110-r1.md) |
| 历史ERPNext E5真实模型开发验证 | 10/16，关键题2/6 | 当时E4运行版本未达门槛，旧失败原样保留，不作为当前v2成绩。[逐题报告](docs/reports/erpnext-development-20261109-r1.md) |
| 历史模拟MES完整开发验证 | 13/16，关键题4/6 | 未达开发门槛，保留误拒、漏答及503记录。[本轮报告](docs/reports/manufacturing-development-20261109-r3.md) |
| 历史制造首期M4正式复验 | 31/40，关键题9/12 | 未通过门槛，真实改进闭环仍待验证；新开发16题不替代该正式结果。[正式复验说明](docs/MANUFACTURING_M4_REVALIDATION.md) |


2026-11-12扩充中文语料后的完整100题隔离验证为**结构89/100、助手非独立语义69/100**，发现覆盖遗漏、数字/日期误拒和业务推论问题，尚未全量通过；[本轮报告](docs/reports/manufacturing-gold100-live-20261112-r1.md)保留全部失败，不与旧16题拼分。

随后新增[100题黄金候选v2](evals/manufacturing_gold_100_v2/README.md)，修订11题的问句/必答范围及3份台账时间格式，并修复字段问法、所选卡边界、编号校验和一处执行请求识别。[修复验收](docs/reports/manufacturing-gold-v2-fixes-20261112-r1.md)后，在新隔离环境单次执行v2：**结构96/100、助手非独立语义82/100**；79题有模型调用、21题零模型，18题未全过，仍有跨工序事实混入和覆盖缺口。031主请求已拒绝，但快照观测失败按运行器失败保留。当轮独立人工/工厂批准0，未更新演示环境；[本轮报告](docs/reports/manufacturing-gold100-v2-live-20261112-r1.md)与旧v1、旧16题分别保留，不拼分或作严格A/B归因。

历史[黄金候选v3完整100题](evals/manufacturing_gold_100_live_v3/README.md)独立隔离单次执行为**结构93/100、助手非独立语义78/100**；79道模型参与题通过58道，21道零模型题通过20道。业务代码未新增修复，22题未全过，包含回答遗漏、无来源补充、输出校验拒答、标注模板差异及身份/供应商问题；084仍将检查要求写成已登记结果。242调用、1,109,868预算Token，无重试补跑或新索引；[完整报告](docs/reports/manufacturing-gold100-v3-live-20261112-r1.md)。旧82/100及七题6/7原样保留，不拼分，不称独立盲测或工厂验收。

</details>

## 自建演示与真实工厂边界

- 已验证的是自建开源ERP/MES的真实HTTP接口、权限、父子对象、来源修订和平台闭环；其中的演示工单、开工记录和审核分配不视为真实工厂执行证据。
- 尚未对接工厂现有ERP/MES、设备采集或正式质量签署系统。实际开工、报工、检验合格、签署及放行属于不同业务事实，平台不代为执行或推定完成。
- OpenMES 映射是逐具体步骤的显式审核分配，审核者须核对在制规则与相关通知；步骤名称不是工序代码，步骤/批次时间不能补为工单实际开工。
- 普通解析与OCR已接入审核发布闭环。历史页面问题的[修复复验](docs/reports/frontend-fixes-20261110-r1.md)与[旧端口部署](docs/reports/frontend-deploy-20261110-r1.md)保留；8000统一工作台已完成正常登录、工作区切换及ERP/MES对象选择检查。其余页面/设备覆盖、视觉解析实测、完整备份恢复演练和真实工厂业务验收尚未完成。
- 当前用于本地演示与技术验证，未建立生产并发容量或未见工厂问题上的准确率承诺；备份目录核验、接口测试和工程替身不能替代上述验收。

## 核心能力

文档入库前已接入[统一保守清洗](docs/DOCUMENT_CLEANING.md)：四种格式共用清洗模块并保留结构、来源页码、规则与前后指纹。清洗版本为 `conservative-v2`，索引解析版本为 `structured-v7`；旧报告保留原版本和原成绩，现有索引不会自动重建。

- ERPNext与OpenMES只读适配、真实父子对象选择、分层实际开工及业务字段引用
- 已审核指导书适用性、书面规则与OpenMES步骤版本分配，保留原始来源及审核历史
- 工单执行选择与步骤映射的会话绑定，来源/权限/资料变化时中止交付
- 业务证据审核、不可变样本、同工单分组及有预算约束的独立质量Worker
- Keycloak OIDC 登录、JWT 签名及 issuer、audience 校验
- 租户、部门、用户和知识库四层权限模型
- 用户授权与部门授权，支持 `viewer`、`editor` 和 `admin` 权限
- 不可变 `RetrievalScope`，检索时强制携带 `tenant_id` 和后端计算的授权知识库范围
- PostgreSQL 16 保存权限、正文与 BM25；Milvus 3.0.2 保存 1024 维向量并使用 COSINE / HNSW
- PDF、DOCX、TXT、Markdown 文档解析、切分和 1024 维向量入库
- 文件内容未变化时跳过重复入库，更新失败时保留旧版本
- Milvus 向量检索、pg_search 0.25.11 持久化 BM25、融合和重排
- 子块检索与重排、SQL 父块原文回取及带权限复核的全文引用预览
- 输入意图识别与有限问题拆分，自动选择普通、自检修复或 Agentic RAG
- 可回答性判断、资料引用和拒答机制
- 文档列表、上传、更新及删除 API
- 租户级问答限流、并发限制及文档数量/存储配额
- 问答阶段耗时、请求 ID 和权限拒绝事件等结构化日志
- Loki 集中日志、Grafana 日志检索和跨服务请求关联
- 事务内审计事件、数据库级防篡改触发器和管理员查询 API
- Worker 心跳、索引队列状态和分层健康检查
- Prometheus 指标、Alertmanager 通知和自动配置的 Grafana 看板
- 开发集、独立测试集和答案级离线评估脚本
- Locust 稳定负载、治理压力场景和自动性能基线门禁
- Docker Compose 本地环境及 GitHub Actions 持续集成
- 同源浏览器工作台，支持企业登录、知识问答、文档管理及索引任务状态查看
- 私有问答证据快照、点赞点踩、反馈列表及用户主动共享后的管理员访问，支持当前权限复核和会话删除级联清理

数据飞轮第一阶段的接口、权限边界、数据库迁移和使用步骤见[问答快照与用户反馈](docs/QA_FEEDBACK.md)。

第二阶段新增[质量工作台与回归样本](docs/QUALITY_REVIEW.md)：共享反馈审核、根因归类、标准与修订留痕、独立导出授权及版本化 JSONL；反馈或语料变化后须复核，不自动改动固定评测集。

第三阶段新增[评测与改进闭环](docs/QUALITY_VERIFICATION.md)：独立预算评测 Worker、固定集与反馈集对比、逐题人工复核、改进记录及关闭前的发布检查。评测须显式允许模型调用；Compose中的质量Worker按profile启用，本机统一部署已运行通用质量Worker，未为部署验收自动创建评测任务。检查不自动部署代码。

2026-10-28 已完成[三阶段本地运行验收](docs/QUALITY_RUNTIME_ACCEPTANCE_20261028.md)：真实认证、索引、问答及预算评测已贯通，并检查权限拒绝和验证关闭门禁；采用隔离租户与合成资料，不作为真实业务准确率或修复收益。

Milvus 的迁移、故障重试与备份恢复步骤见 [Milvus 运维说明](docs/MILVUS_MIGRATION.md)。

输入规划使用本地规则处理简单问题，复杂问题才尝试模型拆分；首轮检索后，
Agent 可决定补查或读取相邻原文。生成后的覆盖记录与引用绑定错误可进行一次有限修复，
不能改写事实或放宽最终校验。工具权限与可选模型调用共享请求预算。
首次生成发现明确证据缺口时，可定向补查一次并再生成一次；没有新增有效证据、权限变化或预算不足时停止。
配置和验证边界见 [输入路由与 Agent 证据收集说明](docs/AGENTIC_RAG.md)。

当前默认重排保留 12 个子块，再回取已授权且版本匹配的父块。上下文默认保留完整父块，仅在剩余字符预算不足时尝试一次受约束的模型章节选取；命中原文及规则识别出的条件、例外、列表和表格强制保留，无法完整放入时明确拒答。配置、回退及验证边界见[上下文构建说明](docs/CONTEXT_BUILDING.md)。
实现与升级步骤见 [父子块说明](docs/PARENT_CHILD_RAG.md)。通用RAG历史评估与对照结果见下文；
2026-10-14 的历史结果保留在 [父子块与回答修复验收](docs/PARENT_CHILD_ACCEPTANCE_20261014.md)。

页面功能、独立预览和验收范围见[浏览器工作台说明](docs/FRONTEND_WORKSPACE.md)。

## 通用RAG历史评测与对照（2026-10-16）

通用[120题评估套件](evals/current/README.md)保留main100题、multihop12题、completeness8题各自成绩。本节为2026-10-16的通用知识库实验及其历史配置，不是当前制造工单、ERPNext或OpenMES版本的验收结果；不同批次不混用分母或评分口径。

<details>
<summary>展开通用120题、100题和复杂多跳历史实验</summary>

历史演进资料按原批次保留：[17份/20题首版](docs/MANUFACTURING_LITE.md)、[60份公开资料v2](docs/MANUFACTURING_PUBLIC_V2.md)、[18份中文原文v3](docs/MANUFACTURING_ZH_V3.md)、[解析缺陷修复](evals/manufacturing_zh_v3/reports/20261029-parser-fix-r1/README.md)、[离线OCR实验](evals/ocr_small_experiment_v1/reports/20261029-offline-r1/README.md)、[原40题开发集](evals/manufacturing_zh_v3/reports/20261029-development-live-r1/README.md)、[原40/80题闭环](docs/MANUFACTURING_CLOSED_LOOP.md)。[最初完整实施方案](docs/MANUFACTURING_IMPLEMENTATION_PLAN.md)包含尚未实施的后续设计。这些历史记录不代表当前待办或最新成绩；不同题集、评分版本、辅助复核与补跑结果分别记录。

### 通用120题历史回归汇总

120题真实运行原始r9成绩为107/120；修复CC-005否定等价表达误扣后，仅重跑该题并通过。该轮汇总为108/120，助手逐题语义复核同为108/120；这是一轮120题加单题更新的汇总，不是另一轮120题全量生成。

| 分组 | 严格自动通过率 / 助手复核准确率 | 最终上下文标注证据召回 |
|---|---:|---:|
| 主回归100题 | 90%（90/100） | 100%（136/136） |
| 多跳12题 | 83.33%（10/12） | 100%（41/41） |
| 完整性8题 | 100%（8/8） | 100%（18/18） |
| 全部120题 | 90%（108/120） | 100%（195/195） |

104道可回答题正确92道（88.46%）；16道资料不足题全部正确拒答。12道未通过项包括11道误拒答和1道漏答关键事实。助手复核为非盲、非独立辅助审核；本套题为合成回归集，不能等同独立业务黄金集或生产泛化准确率。

见[原120题运行](evals/acceptance/current_120_20261016.json)、[CC-005修复与单题重跑](evals/acceptance/cc005_scoring_r10_20261016.json)、[120题助手复核](evals/acceptance/current_120_assistant_review_20261016.json)。后面的100题94%及12题对照为各自历史批次，保留原成绩。

### 100 题整体效果

使用 [100 题 v4](evals/archive/xinghai_v4/README.md)，包含 87 道可回答题与 13 道资料不足题。
该历史批次来自真实模型运行，并按r9规则对保存的原始回答重评分；重评分没有重新生成答案。

| 指标 | 该历史批次结果 |
| --- | ---: |
| 严格自动通过率 | **94%（94/100）** |
| 可回答题严格通过率 | 93.1%（81/87） |
| 最终上下文必要证据召回率 | **100%（136/136）** |
| 必要证据完整的题目比例 | 100%（87/87） |
| 总拒答率 | 19%（19/100） |
| 资料不足题正确拒答率 | 100%（13/13） |
| 可回答题误拒答率 | 6.9%（6/87） |
| 原有 80 题通过率 | 97.5%（78/80） |
| 新增 20 题通过率 | 80%（16/20） |

剩余 6 道失败题最终均误拒答，涉及项目实体/意图理解、覆盖记录、派生数字计算和来源绑定，部分草稿也存在实际比较错误。
在这批题上，主要问题出现在证据取齐之后的理解、生成和校验环节。完整聚合结果及失败题分类见
[100 题最终评分记录](evals/acceptance/scoring_r9_100_20261016.json)。

### 12 道复杂多跳题对照

两组使用相同的 [12 道多跳题](evals/archive/xinghai_multihop/README.md)、经认证的评估账号、有效权限和语料；
实际可读 72 份文档、600 个子块、158 个父块。模型均为 `qwen3.7-flash`、`text-embedding-v4` 和 `qwen3-rerank`。
每题每组运行一次，交替执行先后顺序，共 24 个最终答案。

普通 RAG 基线关闭 Agent、查询规划、模型修复和反馈再生成，保留与当前项目相同的混合检索、Top-12 重排、父块上下文、生成提示、确定性补全和最终校验。
因此它是本项目的单次 RAG 消融基线，结果不能代表所有普通 RAG 实现。

| 指标 | 当前项目 | 普通 RAG 基线 | 差异（当前相对普通） |
| --- | ---: | ---: | ---: |
| 最终答案正确率（本次助手逐题复核） | **91.7%（11/12）** | 66.7%（8/12） | **+25 个百分点** |
| 严格自动通过率 | 91.7%（11/12） | 75.0%（9/12） | +16.7 个百分点 |
| 最终上下文必要证据召回率 | 100%（41/41） | 100%（41/41） | 相同 |
| 总拒答率 | 33.3%（4/12） | 50.0%（6/12） | −16.7 个百分点 |
| 可回答题误拒答 | 1/9 | 3/9 | 少 2 题 |
| 资料不足题正确拒答 | 3/3 | 3/3 | 相同 |
| 平均后端耗时 | 8.98 秒 | 6.27 秒 | **+43.1%** |
| 总报告 Token（含嵌入、重排） | 142,849 | 129,811 | **+10.0%** |
| 物理模型调用次数 | 45 | 36 | 多 9 次 |

差异集中在 `MH-005`、`MH-007`：普通链路因总体判定缺失或可回答状态矛盾被共同校验拒答，当前项目正确回答；
`MH-009`：普通链路比较方向及等号边界错误，自动评分漏检，复核后判错；
`MH-006`：两组均因实测数字和规则来源绑定错误而拒答，当前项目的一次修复仍未解决。

**本轮尚未验证多轮检索的收益。** 两组每题的融合候选、重排结果及最终上下文逐项相同；
当前组有 5 次规划、2 次 Agent 决策（均直接结束）和 2 次修复，没有实际补查、邻块读取或反馈再生成。
观察到的差异集中在答案组织、状态一致性和比较判断，不能从组合消融中单独归因于某个组件。
两组未知用量调用及用例执行错误均为 0；耗时不含 HTTP 网关和初始化，跨模型相加的 Token 不等同于金额。
聚合记录见 [多跳对照结果](evals/acceptance/multihop_comparison_20261016.json)，逐题分析及运行方法见
[分层评估说明](evals/SYSTEM_EVALUATION.md#8-12题复杂多跳成对对照2026-10-16)。

以上为同源合成回归题的测量结果。100 题成绩是自动评分代理，未独立人工核验所有结论；
12 题复核由本次助手完成，单次运行存在模型输出波动，不能据此推断生产环境或未见问题上的稳定准确率。

</details>

## 技术栈

| 类别 | 技术 |
| --- | --- |
| Web API | Python 3.12、FastAPI、Pydantic、Uvicorn |
| 浏览器工作台 | HTML、CSS、JavaScript、Caddy |
| 后台处理 | Python 文档索引、Go 向量同步 |
| 身份认证 | Keycloak、OIDC、JWT |
| 业务接入 | ERPNext、OpenMES、只读 HTTP 适配器与版本化来源契约 |
| 数据库 | PostgreSQL 16、SQLAlchemy、Alembic |
| 向量检索 | Milvus 3.0.2、REST v2、COSINE / HNSW |
| RAG | LangChain、BM25、DashScope Embedding/Rerank/LLM |
| 文档处理 | PyPDF、pdfplumber、python-docx、Tesseract OCR |
| 测试 | pytest、真实 PostgreSQL 集成测试 |
| 工程化 | Docker Compose、GitHub Actions |
| 可观测性 | JSON 日志、Grafana Alloy、Loki、Prometheus、Alertmanager、Grafana |

## 目录结构

```text
.
├── backend/app/              # FastAPI、认证授权、检索和问答服务
│   ├── api/                  # REST API 路由
│   ├── db/                   # ORM 模型、数据库会话及初始化逻辑
│   ├── security/             # OIDC、Principal、知识库及工厂业务权限
│   ├── manufacturing/        # 工单上下文、适用性、步骤映射及会话绑定
│   ├── integrations/        # ERP/MES只读客户端与来源契约
│   ├── knowledge/           # 共享检索、上下文、问答和受限修复
│   │   ├── answer_service.py     # 问答编排入口
│   │   ├── retrieval_service.py  # 检索编排入口
│   │   ├── retrieval/          # 向量、BM25、融合、重排与证据筛选
│   │   ├── context/            # 分块配额、父块章节与上下文构建
│   │   ├── answer/             # 草稿、提示、校验、修复与生成后补查
│   │   └── conversation/       # 会话状态、追问改写与记忆
│   └── quality/             # 反馈审核、样本冻结及预算Worker
├── services/                # 只读适配器、Go 向量同步 Worker 和告警网关
├── deploy/                  # ERPNext/OpenMES独立部署及适配器配置
├── config/                  # 不含凭据的来源映射与评测登记样例
├── docs/                    # 接入说明、架构专题、阶段验收及失败报告
├── migrations/               # Alembic 数据库迁移
├── scripts/                  # 租户初始化、批量入库和评估工具
├── tests/                    # 单元测试、API 测试和集成测试
├── evals/
│   ├── current/              # 通用120题冻结套件
│   ├── erpnext_zh_v1/        # ERPNext独立16题开发验证
│   └── archive/              # 保留的历史套件；其他制造套件各自记录
├── sample_docs/              # 演示文档
├── monitoring/               # Prometheus、Alertmanager、Alloy、Loki 与 Grafana 配置
├── compose.yaml              # 通用知识库基础环境及监控栈
├── compose.unified.yaml      # 通用、ERP、MES 的统一入口和应用服务
├── Dockerfile                # API 生产镜像入口
└── requirements.txt
```

## 统一工作台部署

`compose.unified.yaml` 启动通用、ERP、MES 的 API 和 Caddy 网关。依赖服务、租户与身份配置、平台数据库、Milvus 集合和原件卷由目标环境准备。网关默认绑定本机 `127.0.0.1:8000`。 [统一工作台配置与恢复说明](deploy/unified_workspace/README.md)

- **多工作区 Worker**。叠加 `deploy/unified_workspace/compose.worker-routing.yaml` 并启用 `workers` profile。Python 按工作区路由处理文档索引，Go 消费队列中的向量写入和删除任务，并回收孤儿向量。每条路由限定数据库或 schema、租户及知识库范围、原件目录与 Milvus 集合。质量评估使用独立的 `quality-evaluation` profile。 [路由配置说明](deploy/unified_workspace/README.md#可选的多工作区-worker-路由)
- **制造共享库**。可配置 ERP 审核、写入和索引共享资料，MES 使用只读源连接和原件挂载查询。共享资料的写入归属由路由配置明确；通用工作区管理自己的资料。 [制造共享库说明](deploy/unified_workspace/README.md#可选的制造共享知识库)
- **文档列表缓存**。按工作区配置，默认关闭。启用前需为该工作区应用 Alembic 迁移 `4d2f7a9c1b60` 并准备 Redis。 [缓存配置说明](deploy/unified_workspace/README.md#可选文档列表缓存)

## 快速开始（通用知识库基础环境）

本节用于通用知识库基础环境。统一8000、ERP与MES三工作区的安装和恢复使用[专用Compose说明](deploy/unified_workspace/README.md)；复用本节依赖时，只启动依赖服务，避免同时启动根Compose的API/Worker。现有本机部署继续使用其私有配置，本节命令不用于覆盖该部署。

以下步骤用于新建通用知识库基础服务，不会自动初始化ERPNext/OpenMES、制造租户或业务授权。独立制造环境按[ERPNext](docs/ERPNEXT_INTEGRATION.md)和[OpenMES](docs/OPENMES_INTEGRATION.md)说明配置；已有站点不重复初始化，已有候选按各自配置维护，源码合并或文档更新不要求重建容器和索引。

### 1. 环境要求

- Git
- Docker Desktop，支持 Docker Compose
- Python 3.12，用于初始化 Milvus 凭据、运行测试或直接启动 API
- 可用的对话、Embedding 和 Rerank 模型服务

### 2. 获取代码

```powershell
git clone https://github.com/Heresy0/SOPilot.git
Set-Location SOPilot
```

### 3. 配置环境变量

```powershell
Copy-Item .env.example .env
python scripts/initialize_milvus_secrets.py
```

编辑 `.env`，至少设置以下配置：

- PostgreSQL 数据库名、用户名和密码
- Keycloak 管理员用户名和密码
- OIDC issuer、audience 和 JWKS 地址
- DashScope 对话、Embedding 和 Rerank 模型配置

应用启动时会校验必要环境变量，空值会导致启动失败。不要把包含真实密钥的 `.env` 提交到 Git。

Milvus 密钥保存在被 Git 和 Docker 构建排除的 `.secrets/milvus/`，不输出到终端。
一次性 `milvus-init` 服务修改默认 root 密码、初始化集合及只读 API / 读写 Worker 账号，并执行 SQL 迁移和旧向量导入。
API 和 Worker 仅挂载各自的服务密钥，不持有 Milvus 管理员凭据。业务用户仍然通过 Keycloak 登录。
现有部署启用步骤与密钥维护见 [Milvus 运维说明](docs/MILVUS_MIGRATION.md#服务认证与账号权限)。

### 4. 启动基础服务

首次运行时，先启动 PostgreSQL 和 Keycloak：

```powershell
docker compose up --build -d postgres keycloak
docker compose ps
```

访问 Keycloak 管理后台：

- 地址：<http://127.0.0.1:8080>
- 管理员账号：使用 `.env` 中的配置

在 Keycloak 中创建以下开发环境资源：

- Realm：`enterprise-knowledge`
- Client：`enterprise-knowledge-api`
- Client audience：`enterprise-knowledge-api`
- 测试用户，例如 Alice 和 Bob

本地用户通过 Keycloak Token 中的 `sub` 与数据库中的 `external_subject` 关联。

### 5. 启动 API 和索引 Worker

Keycloak Realm 和模型配置准备完成后，构建并启动根 Compose 的默认服务。

```powershell
docker compose up --build -d
docker compose ps
```

检查 API 及依赖是否就绪。

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/ready
```

就绪时返回 `status: ok`，PostgreSQL、Redis 和 Milvus 均为 `up`。

常用地址：

- Swagger API 文档：<http://127.0.0.1:8000/docs>
- OpenAPI JSON：<http://127.0.0.1:8000/openapi.json>
- Keycloak：<http://127.0.0.1:8080>
- Prometheus：<http://127.0.0.1:9090>
- Alertmanager：<http://127.0.0.1:9093>
- 告警 Webhook 网关状态：<http://127.0.0.1:8090/status>
- Loki 就绪状态：<http://127.0.0.1:3100/ready>
- Alloy 组件状态：<http://127.0.0.1:12345>
- Grafana：<http://127.0.0.1:3000>

查看 API、索引 Worker 和告警通知日志：

```powershell
docker compose logs -f api worker alloy loki alertmanager alert-webhook
```

健康检查地址：

- `/health/live`：API 进程存活检查
- `/health/ready`：PostgreSQL、Redis 和 Milvus 就绪检查
- `/health/indexing`：Worker 心跳与索引队列状态

Worker 默认每 10 秒写入一次心跳，30 秒没有新心跳即视为不可用。
可以通过 `INDEXING_WORKER_HEARTBEAT_SECONDS` 和
`INDEXING_WORKER_STALE_SECONDS` 调整，但失联阈值至少应为心跳间隔的两倍。

### Prometheus、Loki、Alertmanager 与 Grafana

API 在 `/metrics` 导出 Prometheus 文本指标。指标标签只包含请求路由、
状态和处理结果等低基数字段，不包含租户、用户、问题、文档或任务标识。
租户上传配额拒绝通过
`enterprise_tenant_upload_quota_rejections_total{resource}` 统计，
`resource` 仅区分 `documents` 与 `storage_bytes`，不会产生高基数标签。

Prometheus 每 15 秒抓取一次 API，并加载以下告警：

- 索引 Worker 持续不可用
- 排队任务持续超过十个
- 最近十分钟出现最终失败任务
- QA P95 延迟持续超过十五秒

Prometheus 把触发的告警发送给 Alertmanager。Alertmanager 负责分组、
去重、抑制、重复通知和恢复通知，再发送到内部 Webhook 网关。严重告警
等待 5 秒后发送，每 30 分钟重复一次；普通告警等待 10 秒后发送，默认
每 4 小时重复一次。同名 `critical` 告警会抑制对应的 `warning` 告警。

根 Compose 的 `alert-webhook` 服务使用 [Go 告警网关](services/alert_webhook_go/)，
默认在本地接收告警。容器日志记录接收、转发成功或转发失败的事件摘要，网关
导出低基数指标且不保存告警正文。需要转发到接受 Alertmanager JSON 的企业告警平台时，
先创建只供网关读取的独立环境文件：

```powershell
Copy-Item .env.alerting.example .env.alerting
```

然后在 `.env.alerting` 中配置：

```env
ALERT_WEBHOOK_FORWARD_URL=https://alerts.example.com/hooks/your-id
ALERT_WEBHOOK_AUTHORIZATION=Bearer your-token
ALERT_WEBHOOK_TIMEOUT_SECONDS=10
```

`ALERT_WEBHOOK_AUTHORIZATION` 是可选项。不要把真实 URL、令牌或密码提交
到 Git；它们只应保存在本地 `.env.alerting` 或部署平台的密钥管理服务中。外部
端点返回非 2xx 或连接失败时，网关返回 502，让 Alertmanager 自动重试。
`ALERT_WEBHOOK_TIMEOUT_SECONDS` 限制单次外发 HTTP 请求的总耗时，
支持小数秒；上游请求取消时，网关也会取消这次转发。

确认现有网关属于根 `compose.yaml` 的监控项目后，单独构建和更新 `alert-webhook`。
本机统一 8000 工作台继续使用其私有 Compose。

```powershell
$monitoringProject = docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' enterprise-knowledge-alert-webhook
docker compose -p $monitoringProject -f compose.yaml build alert-webhook
docker compose -p $monitoringProject -f compose.yaml up -d --no-deps --no-build --pull never --wait alert-webhook
Invoke-RestMethod http://127.0.0.1:8090/health
```

Grafana 启动时会自动配置 Prometheus、Loki 两个数据源，以及
`Enterprise Knowledge RAG`、`Enterprise Knowledge Logs & Audit` 两个看板。
首次启动前应在 `.env` 中修改：

```env
GRAFANA_ADMIN_USER=admin
GRAFANA_ADMIN_PASSWORD=<强密码>
```

Alloy 通过只读 Docker Socket 发现本项目容器，把日志发送到 Loki。
Loki 在本地保留 7 天日志；`service`、`container`、`environment` 等低基数
字段作为标签，用户、租户、知识库和 `request_id` 不作为标签。需要按请求
排障时，在 Grafana Explore 中使用：

```logql
{stack="enterprise-knowledge", service="api"}
| json
| request_id="<响应头中的 X-Request-ID>"
```

查看已经成功提交到数据库的审计事件：

```logql
{stack="enterprise-knowledge", service="api"}
| json
| event="audit.committed"
```

Loki 本身不负责业务审计的永久保存。权威记录存放在 PostgreSQL
`audit_events` 表中；Loki 中的副本用于搜索、关联和排障。Loki 和 Alloy
端口仅绑定 `127.0.0.1`。生产环境应把 Loki 放在私有网络或认证代理后，
并使用受控的日志采集权限。

### 不可变审计日志

系统对以下安全敏感动作写入审计事件：

- 文档上传并创建异步索引任务
- 文档删除
- 最终失败索引任务的人工重试
- 问答访问成功、拒绝、参数无效或执行失败

上传、删除和重试的审计事件与业务变更使用同一数据库事务。ORM 事件监听器
阻止应用代码更新或删除审计记录，Alembic 迁移还会在 PostgreSQL 中创建
`BEFORE UPDATE OR DELETE` 触发器，防止绕过 ORM 的直接 SQL 篡改。

审计详情采用白名单式最小记录原则：只保存版本号、索引任务 ID、是否可回答、
引用数量等必要字段，不保存 JWT、问题、答案、文档正文、本地路径或存储 URI。
事件保留原始 `tenant_id`、`actor_user_id` 和资源 ID 快照，不使用指向业务表的
级联外键，因此删除业务资源后审计证据仍然存在。

常用指标包括：

```text
enterprise_http_requests_total
enterprise_qa_requests_total
enterprise_qa_request_duration_seconds
enterprise_qa_stage_duration_seconds
enterprise_indexing_jobs_total
enterprise_indexing_job_duration_seconds
enterprise_indexing_workers_active
enterprise_indexing_queue_jobs
enterprise_indexing_oldest_queued_seconds
enterprise_alert_webhook_deliveries_total
enterprise_alert_webhook_alerts_total
alertmanager_notifications_total
alertmanager_notifications_failed_total
```

API 指标由 `api:8000/metrics` 提供；索引执行计数和耗时由 Worker
内部的 `worker:9101/metrics` 提供。Worker 指标端口只暴露在 Compose
内部网络，不映射到宿主机。

启用 Go 向量同步 Worker 后，可以通过内部 `9091/metrics` 抓取轮询、任务和清理指标。多工作区模式的 Go 指标带 `route` 标签；Python 的索引执行指标按进程汇总。 [Go 监控接入](deploy/unified_workspace/README.md#可选-go-向量同步监控)

Alertmanager 和 Webhook 网关分别监听 `9093` 和 `8090`。本地端口只绑定
到 `127.0.0.1`；生产部署时也应通过防火墙、反向代理或私有网络限制访问。

可以随时执行一次不会污染业务数据的通知链路冒烟测试：

```powershell
python scripts/test_alert_pipeline.py
```

脚本会向本地 Alertmanager 注入一条临时严重告警，等待网关接收后输出
`"status": "passed"`，并在退出前自动把该测试告警标记为已恢复。

停止服务：

```powershell
docker compose down
```

`docker compose down` 不会删除数据库和文档卷。只有明确需要清空本地数据时，才使用 `docker compose down --volumes`。

## 浏览器工作台

基础环境使用 [通用入口](http://127.0.0.1:8000/)。启用统一工作台后，可在同一入口切换 [ERP](http://127.0.0.1:8000/erp/) 和 [MES](http://127.0.0.1:8000/mes/) 工作区。
页面使用原生 HTML / CSS / JavaScript，由 FastAPI 同源提供，Docker 镜像自动包含
静态资源，无需 Node.js、前端构建或额外容器。`3000` 端口仍为 Grafana。

- 选择当前账号有权访问的知识库，提交问题并查看答案、引用和耗时；点击引用可预览对应分块原文。每次预览重新校验知识库权限，文档更新或删除后已失效的引用返回 404。
- 查看文档的索引状态、版本、分块数量和更新时间。
- editor / admin 可上传和删除文档、查看索引任务、重试失败任务。
- 上传返回 202 后，页面每 5 秒刷新活动任务；任务完成后文档可用于问答。
- viewer 仅可查看和提问。所有权限仍由 API 校验，前端显示不替代服务端授权。
- 工单模式按当前来源显示ERPNext工序/作业卡或OpenMES批次/步骤选择，切换对象开始新会话；业务字段和文档引用分别预览。
- 在单一管理知识库及具体OpenMES步骤下，具有业务review的管理员可审核指导书映射；质量工作台支持证据审核、冻结版本和预算任务。

初次体验可点击“登录工作空间”，展开“已有访问令牌？临时登录”，粘贴现有
Alice / Bob Access Token。令牌仅保存在页面内存中，刷新后需要重新登录；过期时会
提示重新登录。切换知识库或退出时清空当前页面状态；已保存的私有会话和问答快照在服务器保留，重新登录后按当前权限恢复或查看，详见后文[多轮对话](#多轮对话)。

使用企业账号直接登录前，需要在 Keycloak 的 `enterprise-knowledge` Realm
创建一个浏览器 public client：

1. Client ID：`enterprise-knowledge-web`（对应 `.env` 中可选的
   `OIDC_FRONTEND_CLIENT_ID`，默认使用此名称）。
2. Client authentication：Off；Standard flow：On；Implicit flow 和 Direct access grants：Off。
3. Valid redirect URIs：`http://127.0.0.1:8000/`。
4. Valid post logout redirect URIs：`http://127.0.0.1:8000/`。
5. Web origins：`http://127.0.0.1:8000`。
6. 当前 Keycloak 26.7.4 界面：Settings → Capability config → Require PKCE：On，
   PKCE Method：`S256`，保存客户端配置。其他版本可能使用不同字段名称。
7. Client scopes → `enterprise-knowledge-web-dedicated` → Mappers →
   Configure a new mapper（已有映射时从 Add mapper 菜单进入）→ Audience。
   Name 可填 `enterprise-api-audience`；Included Client Audience 必须从下拉列表
   **点击选中** `enterprise-knowledge-api`（与 `OIDC_AUDIENCE` 一致），
   Included Custom Audience 留空，Add to access token：On，Add to ID token：Off。
   保存后重新打开映射，确认 Audience 的值不是空白。

以上 public client、重定向与来源配置遵循
[Keycloak 浏览器应用说明](https://www.keycloak.org/securing-apps/javascript-adapter)。
前端使用授权码 + PKCE S256，不接收用户密码、不使用 client secret；Keycloak 返回
Token 后仍由原有 JWT 验证和数据库权限链路鉴权。浏览器登录支持自动续期，Token
仅在内存中保存，sessionStorage 只暂存一次性登录 state 和 PKCE verifier。
生产环境需将登录回调、登出回调、Web origins 和 `OIDC_ISSUER` 改为对应 HTTPS 地址。

若登录回到工作台后仍出现“访问令牌无效或已过期”，该提示也可能表示 audience、
issuer 或签名公钥校验失败，不一定是真的过期。优先核对上述 Audience 映射；修改
映射后必须刷新页面并重新登录以取得新令牌，不要关闭后端校验或粘贴令牌到公共网站。

根 Compose 的通用知识库基础环境可用下列命令更新页面与 API。三工作区按[统一工作台指南](deploy/unified_workspace/README.md)更新。

```powershell
docker compose up -d --build api worker
```

本机 `--reload` 运行时刷新页面即可。前端接口及安全头测试可执行：

```powershell
python -m pytest tests/test_frontend_api.py -q
```

若本机已有 Node.js 24，可额外运行无依赖的登录逻辑测试（CI 也会执行）：

```powershell
node --test tests/frontend/auth.test.mjs
```

Node.js 仅用于开发测试；部署和运行工作台不需要安装 Node.js。

## 不使用容器运行 API

PostgreSQL 和 Keycloak 仍可通过 Docker 启动，API 在本机虚拟环境中运行：

```powershell
python -m venv .venv
Set-ExecutionPolicy -Scope Process Bypass
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
python -m alembic upgrade head
python -m uvicorn backend.app.main:app --reload
```

本机运行时，`.env` 中的数据库和 Keycloak 地址应使用 `127.0.0.1`，而不是 Compose 服务名。

## 初始化租户与权限数据

先从 Keycloak 用户详情或访问令牌的 `sub` 字段取得用户 subject，然后执行初始化脚本。

创建首个租户、部门、管理员和知识库：

```powershell
python scripts/bootstrap_tenant.py `
  --tenant-name "示例企业" `
  --department-name "技术部" `
  --subject "<Alice 的 Keycloak sub>" `
  --user-name "Alice" `
  --user-email "alice@example.com"
```

为已有租户创建另一个部门负责人：

```powershell
python scripts/provision_department_manager.py `
  --tenant-name "示例企业" `
  --department-name "人力资源部" `
  --subject "<Bob 的 Keycloak sub>" `
  --user-name "Bob" `
  --user-email "bob@example.com"
```

脚本会输出租户、用户、部门和知识库 UUID，后续入库与接口验证会使用这些 ID。

如果 API 仅在容器中安装了依赖，也可以把命令改为：

```powershell
docker compose exec api python scripts/bootstrap_tenant.py --help
```

## 文档入库

系统支持 `.pdf`、`.docx`、`.txt` 和 `.md` 文件。

TXT 先清理 UTF-8 BOM、空字符与换行，按空行分段，识别明确的编号标题和
`Q1`、`Q:`、`问：` 问答对；长段落使用 500 字、50 字重叠的二次切分。
Markdown 按 `#` 标题和 Setext 标题建立章节路径，代码围栏内不识别标题；
代码块保留缩进与语言标记，超长代码按行切分并为每块补完整围栏。表格按行
切分并重复表头，列表条目与缩进说明尽量一起保留。TXT、Markdown 和 DOCX
复用最终分块生成逻辑，统一附加文档名、章节、内容类型和父单元标识。

当前切分版本为 `structured-v7`。版本升级不会自动重建已有索引，需要重新
提交入库任务；再次入库时版本检查会使旧版本分块重新生成。

PDF 入库采用渐进式处理：先清理重复页眉、页脚和页码，按标题与段落进行
跨页切分，并为分块保留章节和起止页码；检测到表格或多栏内容时使用布局
解析；页面只有图片而没有足够文本时自动使用 OCR。相关运行参数包括：

- `PDF_LAYOUT_ENABLED`：是否启用表格和多栏解析，默认启用。
- `PDF_OCR_ENABLED`：是否对图片页启用 OCR，默认启用。
- `PDF_OCR_LANGUAGE`：Tesseract 语言，默认 `chi_sim+eng`。
- `PDF_OCR_MIN_CHARACTERS`：低于该文本字符数时考虑 OCR，默认 `20`。
- `POPPLER_PATH`、`TESSERACT_CMD`：非标准安装位置下的可执行文件路径。

OCR 只会用于低文本量且包含图片的页面，普通文本型 PDF 不承担 OCR 开销。

### 通过 API 上传

取得访问令牌后，可以在 Swagger 页面点击 **Authorize**，然后调用：

```text
POST /api/knowledge-bases/{knowledge_base_id}/documents
```

上传操作要求当前用户至少具有目标知识库的 `editor` 权限。
接口完成安全暂存和任务创建后返回 `202 Accepted`，响应中的
`indexing_job.id` 是后续查询索引进度的任务标识。文件在任务成功前
不会覆盖已有的正式版本。

每个租户默认最多保存 1000 个文档、占用 10 GiB 文档空间。配额以
PostgreSQL 为权威账本，同时计算正式文档和仍在排队、执行或失败保留期内的
候选文件。上传事务会锁定租户记录，因此多个 API 实例同时接收上传也不会
超卖额度。超额请求返回 `409 Conflict`，并通过
`X-Tenant-Quota-Resource`、`X-Tenant-Quota-Limit` 和
`X-Tenant-Quota-Used` 响应头说明触发的限制。

可以直接为不同租户配置不同额度，例如：

```sql
UPDATE tenants
SET max_document_count = 2000,
    max_storage_bytes = 21474836480
WHERE id = '<tenant UUID>';
```

索引成功后，候选文件预留会转换为正式文档占用；最终失败的候选文件在保留期
内仍占用额度，Worker 清理过期候选文件后自动释放。删除文档时，相关正式占用
和任务预留随数据库级联删除自动释放。历史命令行入库文档可再次运行相同入库
命令，以幂等方式回填 `file_size_bytes`，不会重复生成向量。

索引任务由独立 Worker 执行。可以使用以下接口查询任务状态：

```text
GET /api/knowledge-bases/{knowledge_base_id}/indexing-jobs/{job_id}
```

任务状态依次为 `queued`、`running`，最终进入 `succeeded` 或
`failed`。临时失败会按照任务的最大尝试次数自动重试。
编辑者还可以查询知识库最近的任务，并按状态或文档过滤：

```text
GET /api/knowledge-bases/{knowledge_base_id}/indexing-jobs
GET /api/knowledge-bases/{knowledge_base_id}/indexing-jobs?status=failed
```

最终失败任务的候选文件默认保留 24 小时。在保留期内排除故障后，
可以通过以下接口把任务重新加入队列：

```text
POST /api/knowledge-bases/{knowledge_base_id}/indexing-jobs/{job_id}/retry
```

Worker 还会回收无任务引用的 `.staging`、`.backup-*` 和 `.deleting-*` 临时文件，默认保留 24 小时（`INDEXING_ORPHAN_FILE_RETENTION_HOURS`）。活动任务、仍被任务引用的候选文件及正式文件缺失时可能用于恢复的备份会被保留；清理仅在受管知识库目录内进行。

保留时间由 `INDEXING_FAILED_FILE_RETENTION_HOURS` 控制。超过保留期的
候选文件会由 Worker 清理，此后需要重新上传原文档。

### 通过命令行写入单个文件

```powershell
python scripts/index_documents.py `
  --file "sample_docs/example.docx" `
  --tenant-id "<tenant UUID>" `
  --knowledge-base-id "<knowledge base UUID>" `
  --user-id "<user UUID>"
```

### 批量写入目录

```powershell
python scripts/index_documents.py `
  --directory "sample_docs" `
  --recursive `
  --tenant-id "<tenant UUID>" `
  --knowledge-base-id "<knowledge base UUID>" `
  --user-id "<user UUID>"
```

入库服务会校验 1024 维向量，使用事务替换旧分块，并根据内容和索引配置判断是否跳过重复入库。

## API 概览

所有 `/api` 接口都需要：

```http
Authorization: Bearer <access_token>
```

| 方法 | 路径 | 最低权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/health` | 无 | 健康检查 |
| `GET` | `/health/live` | 无 | API 进程存活检查 |
| `GET` | `/health/ready` | 无 | 数据库就绪检查 |
| `GET` | `/health/indexing` | 无 | Worker 心跳和索引队列状态 |
| `GET` | `/metrics` | 无 | Prometheus 指标，仅建议在内网暴露 |
| `GET` | `/api/knowledge-bases` | 已登录 | 列出当前用户可访问的知识库 |
| `GET` | `/api/knowledge-bases/{knowledge_base_id}/documents` | viewer | 列出知识库文档 |
| `POST` | `/api/knowledge-bases/{knowledge_base_id}/documents` | editor | 暂存文档并创建异步索引任务 |
| `GET` | `/api/knowledge-bases/{knowledge_base_id}/indexing-jobs` | editor | 列出并过滤文档索引任务 |
| `GET` | `/api/knowledge-bases/{knowledge_base_id}/indexing-jobs/{job_id}` | editor | 查询文档索引任务状态 |
| `POST` | `/api/knowledge-bases/{knowledge_base_id}/indexing-jobs/{job_id}/retry` | editor | 人工重试最终失败任务 |
| `DELETE` | `/api/knowledge-bases/{knowledge_base_id}/documents/{document_id}` | editor | 删除文档、分块和受管文件 |
| `GET` | `/api/knowledge-bases/{knowledge_base_id}/audit-events` | admin | 查询租户隔离的知识库审计事件 |
| `POST` | `/api/qa` | viewer | 默认在全部授权知识库内问答，也可指定单个知识库 |

制造业务入口使用独立的业务范围授权，问答还需知识库检索权限：

| 方法 | 路径 | 权限与行为 |
| --- | --- | --- |
| `GET` | `/api/manufacturing/work-orders` | 业务view；授权工单列表 |
| `GET` | `/api/manufacturing/work-orders/{id}/context` | 业务view；读取当前所选工序/卡或批次/步骤上下文 |
| `GET` | `/api/manufacturing/work-orders/{id}/operations` | ERPNext工序子行，业务view；卡列表为其下的 `/operations/{operation_id}/job-cards` |
| `GET` | `/api/manufacturing/work-orders/{id}/batches` | OpenMES批次，业务view；步骤列表为其下的 `/batches/{batch_id}/steps` |
| `POST` | `/api/manufacturing/qa` | 知识库viewer及业务view；三次来源校验、两类引用与快照 |
| `POST` | `/api/manufacturing/conversations` | 知识库viewer及业务view；固定工单及执行选择 |
| `GET/PUT` | `/api/manufacturing/work-orders/{id}/batches/{batch_id}/steps/{step_id}/guidance-mapping` | 指定知识库admin及业务view+review；映射历史、草稿、复核或撤回 |
| `POST/PUT` | `/api/quality/cases` 及其 `/{case_id}` | 管理员审核已共享反馈；制造样本另需业务review和来源复读 |
| `POST/GET` | `/api/quality/datasets` 及其 `/{dataset_id}/samples` | 冻结及导出已批准、已获导出同意的样本，重新校验权限与来源 |
| `POST` | `/api/quality/evaluations` | 创建独立预算验证任务，支持硬零模型模式；由独立Worker执行 |

各层选择编号、`knowledge_base_id`、预期修订及审核状态的完整契约见[制造问答](docs/MANUFACTURING_QA.md)、[ERPNext接入](docs/ERPNEXT_INTEGRATION.md)和[OpenMES审核冻结](docs/OPENMES_GUIDANCE_QUALITY.md)。平台审核接口可写本地审核记录，上游ERP/MES接口保持只读。

普通知识问答请求示例：

```json
{
  "knowledge_base_id": "8e4af664-22c1-480e-9393-36ac401da0f5",
  "question": "开放平台访问令牌默认有效期是多少？"
}
```

成功响应包含答案、是否可回答、引用、拒答原因和各处理阶段耗时。响应头中的 `X-Request-ID` 可用于关联服务端结构化日志和审计事件。

审计查询支持 `action`、`outcome`、`before` 和 `limit` 参数。接口同时强制
校验当前租户、知识库和 `admin` 权限，普通 `viewer`、`editor` 不能读取。

## 测试

运行单元测试和 API 测试：

```powershell
python -m pytest -q
```

运行真实 PostgreSQL 与 Milvus 集成测试（使用名称以 `_test` 结尾的独立测试库）：

```powershell
$env:RUN_POSTGRES_INTEGRATION_TESTS = "1"
$env:MILVUS_INTEGRATION_ADMIN_TOKEN_FILE = ".secrets/milvus/admin_token"
python -m pytest tests/test_milvus_integration.py -q
Remove-Item Env:RUN_POSTGRES_INTEGRATION_TESTS
Remove-Item Env:MILVUS_INTEGRATION_ADMIN_TOKEN_FILE
```

运行编译检查：

```powershell
python -m compileall backend scripts
```

GitHub Actions 会在 Pull Request 和 `main` 分支推送时自动执行：

1. 启动 PostgreSQL / pg_search、Milvus / etcd / MinIO 服务。
2. 安装开发依赖。
3. 编译 Python 源码。
4. 执行 Alembic 数据库迁移。
5. 运行 pytest 和前端 JavaScript 测试，并构建 API 镜像。
6. 测试及构建 Go 告警网关、ERPNext 适配器和向量同步 Worker。向量同步 Worker 额外执行竞态检查和 `go vet`。

## 性能压测与容量基线

项目提供 [Locust 场景](tests/load/locustfile.py) 和自动报告脚本，直接访问正式
OIDC、权限、限流、并发控制和 QA 链路。支持两种模式：

- `steady`：建立正常负载下的吞吐量、P50、P95、P99、错误率基线；429 算失败。
- `governance`：刻意超过租户并发上限；429 算预期结果，5xx 仍然算失败。

新版入口 `scripts/run_load_test.py` 使用固定的简单、复杂多跳和拒答负载，支持全部授权知识库、发出请求前的数量上限、父块引用预览及分阶段耗时。合法 HTTP 响应与可回答性匹配分别检查；通过现有 Prometheus 计数差值观察规划、Agent、修复、反馈和预算行为，不增加监控组件。真实调用需有效 `.env.evaluation` 令牌及显式 `--allow-model-calls`，配置可先用 `--dry-run` 离线检查。
当前版本实测、工具误判及未覆盖路径见 [新版压测验收记录](docs/LOAD_TEST_ACCEPTANCE_20261014.md)；保留原始组合门禁失败结果，不将独立预览回查改写成新的完整压测通过。

2026-10-14 的小规模 HTTP 混合负载中，24 次问答均返回 200，无 5xx 或限流；中位耗时 4.61 秒，P95 为 8.52 秒。
这是历史小样本观测，未建立生产并发容量，也不能与上方本地后端对照耗时直接比较。数据见
[压测聚合记录](evals/acceptance/load_test_20261014.json)。

原始 Locust CSV 和 HTML 写入 `data/load-tests`，不会提交到 Git。汇总脚本会
生成不包含 JWT、问题正文或租户标识的 JSON 报告，并检查最小请求数、失败率、
P95、5xx 数量以及治理场景是否真的出现 429。任一门槛不通过时脚本返回非零
退出码，可直接用作持续集成或发布门禁。

完整准备步骤、PowerShell 命令和推荐参数见
[tests/load/README.md](tests/load/README.md)。

## 答案级评估

统一入口为`python scripts/evaluate.py`，默认使用[当前120题套件](evals/current/README.md)。主回归100题、多跳12题和完整性8题分别评分；多轮8组24轮、权限12项与压测负载单独统计。旧题集已移至[冻结归档](evals/archive/README.md)，历史报告保留原样。

新增 `ranking` 首位排序门禁、Hit@1/3/5、模型原始排名与规则干预诊断，以及 `semantics` 条件/否定/来源断言和绑定实际上下文的独立复核。原 r10 自动代理分继续单独报告；未复核不能当成语义正确。用法与回归范围见[排序与语义评估说明](docs/EVALUATION_QUALITY.md)。

```powershell
python scripts/evaluate.py check
python scripts/evaluate.py system --mode offline --layers parsing --ocr --strict
python scripts/evaluate.py system --mode live --config evals/system_config.local.json --layers retrieval,rerank,context,answer --allow-model-calls --save-traces
# 可加 --group main / --group multihop / --group completeness；--group可重复
```

真实运行需要现有有效JWT及授权。`report.json`的`group_scores`与Markdown分组表保留各组质量指标；题目、事实标准和权限标注未改。Ragas默认复用main组保存的100题答案，压测使用统一套件中的8题负载。

以下保留旧HTTP答案入口的历史兼容用法，需要有效JWT：

```powershell
$env:ENTERPRISE_KB_ACCESS_TOKEN = "<JWT>"

python scripts/evaluate_answers.py `
  --dataset evals/archive/datasets/answer_test.jsonl `
  --knowledge-base-id "<knowledge base UUID>" `
  --category technical `
  --output evals/reports/answer_test_technical.json

Remove-Item Env:ENTERPRISE_KB_ACCESS_TOKEN
```

评估报告包含：

- 可回答性准确率和混淆矩阵
- 可回答问题接受率
- 不可回答问题拒答率与误接受率
- 必要事实覆盖率与事实完整率
- 引用来源准确率、召回率和命中率
- 总耗时及检索、重排、生成等阶段的 P50/P95 耗时

历史独立技术测试集包含 11 条样本。旧报告中，可回答性准确率为 100%，必要事实覆盖率为 92.86%，引用来源准确率和召回率均为 100%；它不是当前版本的完整验收结果。
当前套件中的main组来自[原100题v4](evals/archive/xinghai_v4/README.md)：保留原80题，增加20道南栖题，共87道可回答、13道资料不足。
新增 [12 份南栖业务文档](sample_docs/xinghai_nanqi/README.md) 已按四个知识库各 3 份入库；2026-10-16 本地授权范围内共有 72 份 ready 文档。
运行 `python scripts/build_100_evaluation.py --prepare-corpus` 准备 68 份指定评估原文（其余为未列入清单的旧资料）。
原80题、多跳12题与历史报告继续保留。历史100题批次按r9规则严格自动通过94/100，最终上下文标注证据召回136/136，资料不足题正确拒答13/13；另有6/87道可回答题最终拒答。见[历史100题最终评分记录](evals/acceptance/scoring_r9_100_20261016.json)；该120题历史汇总见上方通用RAG评测表。首轮89/100的[历史快照](evals/acceptance/current_100_20261016.json)保留原样；题集、语料或评分口径不同的总体分数不能直接比较。

可选的 [Ragas旁路评估](docs/RAGAS_EVALUATION.md)复用100题最终答案和实际上下文，不进入问答运行链路。2026-10-16补全参考主体及必要背景、单列必答与可选信息后，同批答案的事实F1均值由0.4235升至0.6851，忠实度由0.9224变为0.9247；诊断筛查通过由16/100变为43/100，与原规则的差异由78题减至51题。答案、上下文及r9事实标准未变，原自动通过仍为94/100；F1不是准确率，残留正确扩展扣分、裁判拆解和少量业务措辞/引用风险。见 [原轮次记录](evals/acceptance/ragas_saved_100_20261016.json)与[完整参考对照](evals/acceptance/ragas_reference_comparison_100_20261016.json)。
历史结果与已知问题见 [2026-10-14 验收记录](docs/PARENT_CHILD_ACCEPTANCE_20261014.md)，扩容收据见 [2026-10-16 扩容快照](evals/acceptance/nanqi_expansion_20261016.json)。

## 权限与数据隔离

权限隔离不是只在 API 路由中完成。核心检索仓储要求调用方提供不可变的 `RetrievalScope`，数据库查询同时使用：

- `tenant_id`
- `knowledge_base_id`

因此，即使上层误传文档 ID，底层检索也不会跨租户或跨知识库返回数据。现有测试覆盖 Alice、Bob 分属不同部门时的知识库访问隔离，以及跨知识库向量检索隔离。

## 文档生命周期

- 同一知识库中的同名文件再次上传时视为更新。
- 文件内容和索引配置未变化时跳过重复入库。
- 更新成功后文档版本号递增。
- 更新过程使用事务替换分块；向量生成或写入失败时保留旧版本。
- 删除接口同时清理数据库文档记录、向量分块和受管文件。
- 删除服务只允许删除受管文档目录中的文件，不会删除原始样例文件。

## 多轮对话

知识问答页面支持新建、恢复和删除私人对话。对话按租户、用户和检索模式隔离；单库对话仍绑定原知识库，全范围对话单独保存。切换范围或退出登录会清除页面中的当前对话。重新登录后可从“最近对话”恢复历史。

启用前先迁移数据库，再重启 API 服务：

```powershell
python -m alembic upgrade head
```

接口使用方法：

1. `POST /api/knowledge-bases/{knowledge_base_id}/conversations` 创建对话，得到 `id`。
2. `POST /api/qa` 传入 `knowledge_base_id`、`question` 和 `conversation_id`，后续追问复用同一 ID。
3. `GET /api/knowledge-bases/{knowledge_base_id}/conversations` 获取当前用户最近的对话（默认 20 条，支持 `limit` / `offset`）。
4. `GET /api/knowledge-bases/{knowledge_base_id}/conversations/{conversation_id}` 恢复历史（默认最近 100 轮，支持 `limit` / `before`；`next_before` 用于继续读取更早的记录）。
5. `DELETE /api/knowledge-bases/{knowledge_base_id}/conversations/{conversation_id}` 删除对话及其全部历史。

不传 `conversation_id` 的 `/api/qa` 请求仍是原来的单轮问答，不保存历史，保持原响应字段。多轮响应增加 `conversation_id` 和 `conversation_context_ms`，原 `timings.total_ms` 包含上下文处理耗时。

前 **6 轮** 沿用原有追问处理：用最近问题、独立检索问题和有长度限制的回答消解指代。第 **7 轮起**，同一次追问改写调用还会维护结构化会话摘要，并使用摘要与最近 6 轮原始用户问题构建独立问题。摘要保留查询对象、时间、版本、过滤/排除/例外条件及未经核实的用户业务陈述；每项必须有原始用户问题的轮次和连续引文。摘要阶段不输入助手回答或历史改写结果，避免把模型输出变成用户事实。第一轮不调用改写模型，不增加单独的摘要调用。

完整问答和引用保存在 PostgreSQL；结构化摘要写入 `conversations.memory_json`，最多 16 项、4 组未决冲突、8 KiB。窗口外的原始历史不会直接进入模型，但已提取的早期条件可以通过摘要保留。明确更正保留来源并替换旧条件；同一对象和场景的不同值未经更正会标记冲突，本题相关时先澄清；不同对象、时期、版本或场景分别记录。历史金额/业务数值不能被带入当前问题作为计算前提，需用户本轮重新写明或由检索资料提供。摘要和历史均**不是答案证据**，每轮仍执行现有授权检索和最终校验。

`CONVERSATION_MEMORY_ENABLED=false` 默认关闭实验摘要，使用 6 轮窗口的改写方式；显式设为 `true` 后启用结构化摘要。隐私截止点仍生效。旧长会话只从当前可读窗口建立摘要，并记录覆盖起点，不补读全部历史。摘要不保证无损保存或识别所有自然语言冲突，不包含长期用户画像或跨会话记忆。详见 [会话摘要与冲突管理说明](docs/CONVERSATION_MEMORY.md)。

**摘要目前仍属实验功能**：[真实模型 42 轮验证](docs/CONVERSATION_MEMORY_LIVE_20261014.md) 中三组完整场景均未通过，主要问题是结构化提案适配与失败恢复。2026 年 10 月 28 日合并时将代码默认值与示例配置改为关闭，保留原失败记录；显式环境配置仍优先，不放宽最终校验。

同一对话的并发写入返回 `409`；超时租约可自动恢复，旧请求不能覆盖新历史。问答轮次、摘要更新与成功审计一起提交，失败不留下半轮或新摘要。权限依赖由服务端合并，观察到撤权时清空摘要并持久化历史截止点，重新授权后也不会沿用该截止点之前的上下文。此隐私重置独立于问答成功，失败请求也不能撤销已经观察到的权限变化。模型调用前后和结果提交前重新检查用户与固定知识库范围的权限。

历史内容属于敏感业务数据：审计只记录动作与统计，不包含问题、回答和正文；部署时仍需配置数据库访问控制、备份加密和历史保留策略。页面只展示最近 20 段对话、恢复最近 100 轮，更早记录可以通过分页接口读取。浏览器超时后请先恢复该对话确认是否已完成，再决定重试（目前没有请求幂等去重）。

## 默认跨授权知识库问答

登录后默认选中“全部可访问知识库”，无需先选部门即可提问。左侧的具体知识库是可选筛选；文档上传、删除和索引任务仍必须选择一个具体知识库。

`POST /api/qa` 的 `knowledge_base_id` 可省略或传 `null`，后端根据登录身份重新计算同租户的公共知识库、部门授权和用户直接授权；指定 ID 时维持原单库模式。客户端不能自行提供授权知识库列表。没有任何可读知识库时返回 `403`，不会退化成无过滤搜索。

```json
{"question": "开放平台令牌过期后怎么处理？"}
```

多轮全范围模式使用 `POST/GET /api/conversations` 和 `GET/DELETE /api/conversations/{conversation_id}`，分页参数与单库接口一致。创建后将 `conversation_id` 传给问答接口，保持 `knowledge_base_id` 为空。原 `/api/knowledge-bases/{knowledge_base_id}/conversations` 接口及已有历史继续有效，两种模式的会话 ID 不能混用。

向量检索和 BM25 都先按 `tenant_id + 授权知识库 ID 集合 + ready 文档` 过滤，再取候选；跨库共享 30 条融合候选及默认 12 条重排子块结果预算，不会按知识库数量增加完整问答调用。每条引用携带 `knowledge_base_id` 和 `knowledge_base_name`，用于展示来源所属库；父块展开还需 SQL 复核权限与版本。

每轮历史保存当时的完整授权检索范围。后续权限缩小时，可能受影响的旧轮次及标题会被隐藏，追问改写只使用最后一个失效轮次之后的安全历史。此策略是保守的：即使旧回答只引用了其他库，只要该轮曾允许检索的某个库不再可访问，也会隐藏该轮；保存的数据库原始历史不会被删除。新增授权不会把历史对话变成单库对话，旧单库对话也不会自动扩大范围。

新增迁移 `b8d0f2a4c607`：会话知识库字段允许为空，并添加轮次授权范围快照和跨库会话的租户外键。启用前停止 API/Worker 写入、执行 `python -m alembic upgrade head`，再重启服务并刷新页面。若数据库仍未完成前面的 BM25 迁移，请先按下面“已有环境升级”准备 pg_search 镜像，不要跳过迁移或手工修改 Alembic 版本号。回滚发现全范围会话时会拒绝执行，要求先导出并处理，避免静默丢失记录。

## PostgreSQL 持久化 BM25

正式问答链路使用 `pg_search 0.25.11` 的 BM25 索引，不再每次读取整个知识库并在 Python 内存中重建关键词索引。检索流程仍为：向量候选 30 条 + BM25 候选 30 条 → 加权 RRF（0.6 / 0.4）取 30 条 → Qwen 重排取 8 条；重排失败时保留原 RRF 降级行为。

- 新增 `document_chunks.keyword_text`，保存 jieba 搜索分词后的文本；正文、引用和向量字段不变。
- 入库、更新、历史回填、查询共用 `jieba-v1` 分词规则，保留中文词、数字、错误码和接口标识符；扩展使用 whitespace tokenizer，避免再次按英文规则切词。
- 关键词查询绑定参数，并在同一条 SQL 中限制租户、知识库和 `ready` 文档，再排序取前 N 条；不会先取全局候选再做权限过滤。
- BM25 索引由数据库持久化，分块的插入、更新、删除和回滚随数据库事务生效；不再维护独立内存缓存。
- API 和 Worker 启动时检查扩展版本、预加载配置和索引状态。缺少扩展时明确报错，不会偷偷回退到全库扫描。Python BM25 工厂只保留给小型离线评估和单元测试。

数据库镜像基于原来的 PostgreSQL 16 / Debian Bookworm / pgvector 0.8.6，额外安装固定版本、校验 SHA256 的 pg_search 安装包。该镜像里的 vector 扩展是 pg_search 的依赖，也供历史迁移使用；当前业务不再保存 SQL embedding 列或使用 pgvector 向量查询。支持 amd64 / arm64，保持原数据库主版本、数据目录和 Compose 数据卷不变。已有数据卷不会重新运行初始化脚本，所以 Compose 显式设置 `shared_preload_libraries=pg_search`。

### 已有环境升级

先备份数据库并确认备份可恢复，安排维护窗口，等待正在执行的索引和问答请求结束。以下步骤会重启数据库，并暂停 API/Worker；**不要删除数据卷，也不要更换 PostgreSQL 主版本**。

在已安装新分支依赖的虚拟环境中执行（本机 `.env` 的 `DATABASE_URL` 应指向要升级的数据库）：

```powershell
docker compose build postgres api worker
docker compose stop api worker
docker compose up -d --no-deps postgres
docker compose ps postgres
# 确认数据库 healthy 后，再执行迁移。
python -m alembic upgrade head
docker compose up -d api worker
```

迁移会为现有分块按每批 500 条回填关键词文本，再建立索引；**无需重新上传文档，也不会重新调用 Embedding**。批处理控制的是内存，不是分批提交：整个迁移使用一个事务，DDL 和索引构建可能持锁，数据量大时应先在数据库副本演练耗时和磁盘需求。该迁移需要 Python 读取正文，不能使用 `alembic --sql` 离线生成回填。

若迁移失败，不要启动新版本 API/Worker；先排查日志和数据库资源再重试。降级迁移只移除 BM25 索引和 `keyword_text`，保留正文、向量及共享的 pg_search 扩展；代码也必须同步回到旧分支，不能让新代码连接降级后的表结构。

### 检索质量与验证

旧内存 BM25 的统计范围是当前知识库，新索引的词频统计范围是整张分块表，因此排序不保证与旧实现完全一致；授权过滤仍然只返回指定租户和知识库内的有效分块。合并前应使用现有检索测试集复测召回和排序质量。本次不调整融合权重和重排参数，也不引入 Elasticsearch。

修改分词规则或 jieba 词典时，需要新的分词版本并重新回填/重建关键词索引，不能仅改查询端。上线前还应核对所选 pg_search 版本的许可和部署要求。

独立集成测试需先在专用测试数据库执行迁移，数据库名称必须以 `_test` 结尾；不要指向业务数据库：

```powershell
$env:BM25_TEST_DATABASE_URL = 'postgresql+psycopg://test_user:test_password@127.0.0.1:55433/enterprise_bm25_test'
$env:RUN_BM25_INTEGRATION_TESTS = '1'
python -m pytest tests/test_pg_bm25_integration.py -q
```

测试覆盖真实扩展的中文、数字/错误码匹配，租户与知识库过滤先于 LIMIT，非 ready 文档排除，以及分块更新、删除和回滚。CI 使用同一个数据库 Dockerfile 构建镜像，并运行 BM25 和 Milvus 集成测试。

实现采用固定版本的 [pg_search v0.25.11](https://github.com/paradedb/paradedb/tree/v0.25.11)，索引与查询 API 参考该版本的 [create-index](https://github.com/paradedb/paradedb/blob/v0.25.11/docs/documentation/indexing/create-index.mdx)、[whitespace](https://github.com/paradedb/paradedb/blob/v0.25.11/docs/documentation/tokenizers/available-tokenizers/whitespace.mdx) 和 [match](https://github.com/paradedb/paradedb/blob/v0.25.11/docs/documentation/full-text/match.mdx) 文档。

## 业务版本选择与受限计算

通用问答链支持业务有效期元数据、候选版本选择与来源绑定的时间/金额计算校验，单轮和多轮共用混合检索与重排。该通用能力本身不新增业务表；制造模式另有工单绑定、步骤审核和冻结记录，按[适用性审核](docs/MANUFACTURING_APPLICABILITY.md)及[步骤审核说明](docs/OPENMES_GUIDANCE_QUALITY.md)运行。已有索引不自动重建，通用版本/计算限制见 [RAG 可靠性说明](docs/RAG_RELIABILITY.md)。

## 当前项目边界

项目当前用于本地开发、功能演示和技术方案验证。具体边界见前文；后续重点是：

- 保持当前主版本，以真实使用反馈和Trace定位覆盖遗漏、无依据补充、实体混用及误拒；改动同时检查原成功题与边界。新的真实模型验证须独立授权和记账，不自动重跑关闭批次或更新历史成绩。
- 使用获授权的工厂接口和资料校验主数据、工艺适用性、时间精度、权限及来源一致性，并由业务人员独立验收；当前自建演示不能代替这一步。
- 统一工作台和可移植模板已完成相应检查，后续补齐页面与设备覆盖、视觉解析实测及新机器完整恢复演练；离线Compose校验和备份目录核验不等于恢复成功。
- 按实际文档规模、请求负载和部署条件验证容量、故障恢复、密钥与存储管理及升级策略；历史小样本压测不构成生产容量承诺。

## 开发流程

建议每个阶段使用独立分支：

```powershell
git switch main
git pull origin main
git switch -c codex/<feature-name>
```

提交 Pull Request 前至少执行：

```powershell
python -m compileall backend scripts
python -m pytest -q
git diff --check
```

## 文档清洗与切片增强

清洗、条件关联、片段用途、OCR 待复核与旧索引兼容说明见 [文档清洗与切片](docs/DOCUMENT_CHUNKING.md)。本地只读检查可使用 `scripts/inspect_document_chunks.py`，不会生成向量或修改数据库。

最新回归优化说明见 [历史追问、答案完整性、OCR校对与评分](docs/RAG_REGRESSION_OPTIMIZATION.md)，包括无需全量重新入库的边界，以及按题号/会话组定向复测方法。

合成语料声明与业务正文的分离原则、备份和更新校验说明见 [业务语料来源治理](docs/CORPUS_PROVENANCE.md)。该操作只处理星海测试文档，不会在通用解析器中删除法律或测试相关词语。

## 模型 Token 与成本审计

问答、追问改写、查询/文档向量化和重排的实际调用用量可独立保存在 PostgreSQL，并接入管理员接口、分层评估报告与 Grafana。未知用量不记为零，价格可配置且保留调用时快照。新增迁移后无需重新入库。配置、权限与准确性边界见 [模型用量审计](docs/MODEL_USAGE_AUDIT.md)。

## 小规模知识库扩容语料

新增的[星海澄川扩容包](sample_docs/xinghai_expansion/README.md)包含20份分部门Markdown文档和
[统一80题评估题集](evals/archive/xinghai_v3/README.md)中的20道新增题及证据标注，覆盖历史版本、相似故障、实际验收与跨库关联。
生成过程仅使用本地Python；原语料与题集保留。只入库`documents`中的业务文件，评估答案不得入库。

原30份合成基准原文及其清单已纳入`sample_docs/xinghai_base`，克隆后无需本机历史输出。
运行`python scripts/merge_xinghai_evaluation.py --prepare-corpus`即可准备50份统一评估原文；CI执行相同准备与校验。

## License

当前仓库尚未声明开源许可证。如需公开复用或接受外部贡献，请先增加明确的 `LICENSE` 文件。

### 请求可靠性补充

嵌入请求默认超时 30 秒，可通过 `EMBEDDING_TIMEOUT_SECONDS` 在 0 至 120 秒内配置（不含 0）。问答执行期间自动续期 Redis 并发租约；续期失败或租约丢失时返回 503，避免将失去并发保护的请求记为成功。知识库列表与全范围检索通过固定次数查询汇总当前公共、部门及个人授权，仍在每次请求重新鉴权。

引用预览接口为 `GET /api/knowledge-bases/{knowledge_base_id}/documents/{document_id}/chunks/{chunk_id}`；带 `parent_id` 时复核当前子父映射并返回父块全文，否则返回子块原文。每次预览重新鉴权，只读取当前就绪版本，响应禁止缓存。

同年日期省略年份及季度对比现在保留各期证据；跨年或无法确定年份时不猜测。2026-10-13的实现、真实80题基线、4题修复复测及剩余问题见 [可靠性验收记录](docs/RELIABILITY_ACCEPTANCE_20261013.md)。
