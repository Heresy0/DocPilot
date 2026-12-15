# 合同平台架构与五阶段验收清单

系统以合同、版本和原文证据为核心。Vite 和 TypeScript 构建独立工作台，Caddy 提供同源入口。FastAPI 接收请求，后台任务异步处理文档和索引。智能分析、合同档案、任务中心、最近分析和系统管理共用同一身份与合同库权限。模块职责和源码阅读路径见[开发指南](../DEVELOPMENT.md)。

## 产品功能与验收清单

| 阶段 | 交付内容 | 验收方法 |
| --- | --- | --- |
| 一、结构化字段与原文检索 | 档案及条款候选、复核和修正、连续原文查找、字段和复核条款筛选 | 检查页码和表格坐标、历史版本、相近公司、无证据和撤权。[字段与条款](verified-terms.md) |
| 二、跨合同分析 | LangGraph 调度查询、比较、补查、汇总、版本和补充协议工具，支持范围内追问和可选本机或逐次授权的 Qwen 生成 | 同一公司多份合同一次比较付款与违约，逐条打开原文，核对金额及历史版本。[分析](analysis.md) |
| 三、处理与存储 | 解析和索引队列拆分、原件双写、解析产物归档、分权限缓存、DOCX 和复核扫描件差异 | 重放消息、中断 Worker 和数据库、核验旧指针和恢复、逐字节比对 MinIO。[运行维护](../deployment/operations.md) |
| 四、评测与监控 | 64 份合成合同、72 个版本的可重复评测。Prometheus、Alertmanager、Grafana | 统计检索、字段、OCR、引用、时延、吞吐及失败。停用隔离指标采集器，验证告警触发和恢复。[质量报告](../evaluation/quality.md) |
| 五、工作台与发布 | 任务分页和重试、操作审计、记录回看、库权限管理、Compose、CI、备份与回退 | 校验部门继承、并发授权、撤权、浏览器 PKCE、桌面和窄屏、空环境启动及断网恢复 |

## 组件和信任边界

[前端工程](../../frontend/README.md)单独构建和发布。浏览器向同源 `/api/*` 发送访问令牌，`/ui/config` 仅包含公开运行参数。默认 8012 端口由 Caddy 持有，API 与监控通信保留在 Compose 网络。详见[迁移和回退步骤](../deployment/frontend.md)。

```mermaid
flowchart LR
  U["浏览器 · DocPilot"] -->|"授权码 + PKCE"| K[Keycloak]
  U -->|"同源入口"| UI["Caddy · 前端镜像"]
  UI -->|"HTML / CSS / JS / 字体"| F["Vite 静态产物"]
  UI -->|"业务 API 和公开配置"| A[FastAPI]
  A -->|验签| K
  A -->|权限、版本、筛选、审计| P[(PostgreSQL)]
  A --> G[LangGraph]
  G -->|限定范围| P
  G --> B["BM25 + 向量召回 + RRF + 重排"]
  B --> M[(Milvus)]
  B --> E[本机嵌入和重排]
  G -->|可选的有据选句| L[本机模型或授权后的 Qwen]
  G -->|独立授权的主题解析| QW[Qwen 主题与澄清信号]
  A --> C[(Redis 加密缓存)]
  A --> V[(原件卷)]
  A --> O[(合同 MinIO)]
  P --> R[Outbox 发布器]
  R --> Q[RabbitMQ]
  Q --> W[解析 Worker]
  Q --> I[索引 Worker]
  W --> P
  W --> V
  W --> O
  I --> M
  I --> P
  P --> X[只读归档进程]
  X --> O
  A --> H[Prometheus]
  Q --> D[队列指标采集]
  D --> H
  H --> Z[Grafana 和 Alertmanager]
```

- PostgreSQL 保存业务事实、授权、抽取结果、版本指针、任务和审计。Keycloak 签发身份令牌，合同库根据租户、用户及部门计算权限。写入授权需管理员权限，更新时校验旧值。可通过部门继承权限，删除直接授权后仍须核对最终权限。
- 文件内容按随机对象键保存。专属 MinIO 提供原件副本和内容寻址的解析 JSON，另有独立的向量存储后端。解析归档不进入在线问答。缓存和向量都不能授予读取权限。
- 页面服务、发布器与 Worker 使用同一应用镜像。可选的索引、缓存、对象存储、告警与模型服务由 Compose 覆盖文件组合。基础词法模式和本机混合模式有各自的部署入口。

## 核心关系

```mermaid
erDiagram
  KNOWLEDGE_BASE ||--o{ CONTRACT : scopes
  CONTRACT ||--o{ CONTRACT_VERSION : owns
  CONTRACT_VERSION ||--o{ CONTRACT_CHUNK : locates
  CONTRACT_VERSION ||--o| CONTRACT_EXTRACTION : suggests
  CONTRACT_VERSION ||--o{ CONTRACT_FIELD_REVIEW : verifies
  CONTRACT_VERSION ||--o{ CONTRACT_TASK : processes
  CONTRACT_TASK ||--o{ CONTRACT_STAGE_RUN : records
  CONTRACT_TASK ||--o{ CONTRACT_OUTBOX : emits
  CONTRACT_VERSION ||--o{ CONTRACT_AMENDMENT : base
  CONTRACT_VERSION ||--o{ CONTRACT_AMENDMENT : amendment
  KNOWLEDGE_BASE ||--o{ CONTRACT_ACCESS_AUDIT : audits
  CONTRACT ||--o{ CONTRACT_AUDIT : logs
  USER ||--o{ CONTRACT_QUERY_TRACE : queries
```

版本记录分别维护最近上传版与当前生效版。补充协议显式标注两侧版本、原文位置、主题和影响说明。同一片段中出现多个主题时，归档会记录共用来源。仅凭共现无法认定因果、优先级或替代效力。

## 上传、发布与恢复

```mermaid
sequenceDiagram
  participant U as 用户
  participant A as API
  participant DB as PostgreSQL
  participant O as 原件卷与对象存储
  participant Q as Outbox 与 RabbitMQ
  participant W as 解析 Worker
  participant I as 索引 Worker
  U->>A: 上传版本
  A->>O: 保存并验证原件
  A->>DB: 登记版本、任务、待投递事件
  A-->>U: 202 和任务标识
  DB->>Q: 领取待投递事件
  Q->>W: 幂等领取解析阶段
  W->>O: 读取并校验
  opt 有待复核扫描页
    W->>DB: 暂停等待逐页复核
    U->>A: 对照扫描页修订并提交
    A->>DB: 保存复核内容
  end
  W->>DB: 保存片段、候选及后续任务
  DB->>Q: 发布索引阶段
  Q->>I: 租约领取
  I->>I: 构建并检查对应版本索引
  I->>DB: 事务提交就绪状态和当前版本指针
  DB-->>U: 工作台刷新进度
```

消息可能重复，任务通过阶段、状态和租约控制业务提交。异常按阶段记录，租约过期后可重新领取。失败新版本保持原生效版本可查，索引重试复用已有解析结果。OCR 复核是人工暂停，不能按超时任务直接跳过。单 Worker 模式可继续处理已有队列。

## 查询与引用

1. 核对身份、可读合同库、版本范围。编号、公司、日期和币种金额等精确条件交给 SQL，复核后的条款才进入精确筛选。
2. 原文查找按连续文本匹配。条款问题在授权范围内组合词法与向量候选，按 RRF 融合并重排，逐版本返回证据与缺项。
3. 综合分析按请求调用补查、上下文、版本差异和协议工具。合计覆盖筛选全集且按币种分列，逐份证据只覆盖当前页。追问继承上一页范围，再检查权限和版本。
4. 本机和 Qwen 生成只能选取提供的句子和可比项目，期限差值由后端计算。生成校验失败时保留确定性结果。每个来源携带版本、分块和页码或文档锚点。
5. 回看记录和打开原件都会重新校验当前权限。追踪记录保存问题指纹及证据定位，无法通过历史记录读取已经撤权的原文。

[返回首页](../../README.md) · [结构化接口](structured-query.md) · [部署与恢复](../deployment/README.md)
