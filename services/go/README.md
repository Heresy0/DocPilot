# DocPilot 上传服务

单份与批量统一异步登记。客户端见 [HTTP 契约](../../api-contracts/uploads.md)，复测见[隔离步骤](../../scripts/loadtest/README.md)。保留[前三阶段基线](../../docs/architecture/go-upload-results.md)和[第四阶段同步基线](../../docs/architecture/go-resumable-results.md)。架构切换、故障、性能和盘点证据见[第五阶段验收](../../docs/architecture/go-async-results.md)。本分支不更新正式部署。

```mermaid
flowchart LR
    Web[合同档案页] --> Edge[Caddy]
    Edge -->|会话、分片、授权、排队| API[Go API]
    Edge -->|查询、下载、复核| Py[Python API]
    API -->|仅原任务重试| Py
    API -->|固定版本| Stage[(私有 contract-staging)]
    API -->|事务一| DB[(PostgreSQL contracts)]
    DB -->|到期事件| Relay[Go Relay]
    Relay -->|contract.import.single| S[单份订阅]
    Relay -->|contract.import.batch| B[批量订阅]
    S & B --> Import[Go Import Worker]
    Stage --> Import
    Import -->|事务外校验| Disk[(共享原件卷)]
    Import -->|条件写入和回读| Vault[(私有 contract-originals)]
    Import -->|事务二| DB
    Py --> DB
    Relay -->|contract.documents 或 contract.index| Doc[Python 文档 Worker]
    Doc -->|解析、索引和发布| DB
```

## 调用边界

- [cmd/api](cmd/api/main.go) 组装连接池、身份校验、角色和 HTTP 入口。同一个二进制可以用独立的数据库和存储账号执行清理或只读对账。API 只读写暂存，不挂正式原件卷、归档密钥或消息凭据。AMQP 客户端只进入 Relay 和 Import Worker 两个二进制。
- [platform](internal/platform/identity.go) 只接受一份 Bearer 凭据。用现有 Keycloak 的 JWKS、RS256、签发方、受众、签发时间、生效时间及有效期核验身份。上下文只携带已验证的 sub 与截止时间。授权依据主库中的唯一主体绑定、有效用户和租户、有效合同库、个人授予或有效部门成员关系和编辑授权。公司可见不提供编辑权。发起人与租户还须和会话、批次一致。
- [imports](internal/imports/) 做清单映射和预检，按批次摘要确认有效行。行键、原始顺序、当前会话和行修订保存在 uploads.items。修正文件时锁定原会话和行，确认未受理且已经明确拒绝或过期，保留 uploads.revisions 关联。前端按清单顺序暂存，对已核实的修订成组确认授权，再请求派发。不同组可交错处理。关闭网页后，已排队的操作仍可推进。
- [上传 HTTP 层](internal/uploads/submit.go) 和[批量 HTTP 层](internal/imports/dispatch.go) 调用同一 [Apply](internal/uploads/dispatch.go)。[Import Worker](cmd/import-worker/main.go) 通过 [Consume](internal/uploads/delivery.go) 验证消息、派发和授权，再调用 [Execute](internal/uploads/execution.go)。执行层不接收 HTTP 对象、令牌或消息确认句柄。用户授权头仅在向固定内网地址发起原文档任务重试时转交 Python，禁止重定向。数据库、日志和消息不保留 Token。
- [Relay](cmd/relay/main.go) 为单份、批量、文档各维护独立连接和一个在途确认。[事件](internal/events/events.go) 由已知类型决定队列。文档事件沿用 Python 消费者的正文、message_id、kind 与当前阶段映射。`relay compare` 在只读事务输出路由，既不抢占也不发消息。

- [storage](internal/storage/) 负责按版本读取、格式安全检查、保存与核验原件、暂存清理、只读盘点。[contracts](internal/contracts/) 负责结构化字段、授权查询和业务 SQL。旧 Python Register、Lookup 和跨服务登记回执不参与运行。原 Python 合同查询、编辑、下载、OCR、任务重试、发布、检索链路继续工作。
- 两类上传复用一套委托。明确确认后保存两小时、可撤销的授权，绑定 Keycloak 主体摘要、操作指纹、库、目标、动作和对象版本，批次另绑清单和修订。以主库时间为准。Worker 核对仍有效的原用户外部身份、租户、部门成员关系、合同库编辑权和委托。失效需本人重新确认。

## 原件和事务

1. 先核验权限和限制。在租户、发起人、请求键作用域保留会话，批次按行生成 `batch:<会话 UUID>`。同键复查规范化参数。一把短期事务级 advisory lock 串行处理暂存配额预留，按每次可能落库的对象版本保守计费。传输期间不持有该锁。成功接收后再锁授权链、保存实际 SHA-256、长度和不可替代的暂存版本。校验失败时仅更新当前传输代次。
2. **事务一** 按固定顺序锁定所选会话和当前修订，核验身份、委托、文件、批次及写入模式。原子保存排队状态、派发和导入事件。已处理的相同操作直接返回进度。历史组等待真实前驱发布的行先记为 blocked，满足顺序条件后才产生消息。Worker 以独立的短事务 [claim](internal/uploads/transaction.go) 复查上述绑定、授权和派发代次，取得 2 分钟执行租约。任务执行时限 90 秒。

3. 释放连接后按指定版本读取暂存，流式写入独占临时文件，核对精确长度和整件摘要。校验文件名和 PDF 文件头。DOCX 检查 ZIP 成员、展开量、路径、加密、宏、内容类型与包关系，限制 4096 个成员、96 MiB 展开量、每份清单 1 MiB，拒绝 DTD。格式接收与可成功提取文本分开判定。先在同一授权合同中预查同摘要且字段兼容的历史版本，命中时免去新原件写入。
4. 新内容先持久化候选键和当前尝试代次。在共享原件卷内用随机文件名、同步写入和无覆盖硬链接落盘，重读本地摘要。正式对象使用 `contracts/v1/<去连字符租户 UUID>/<随机 32 位十六进制名>.<扩展名>`。通过条件 PUT 创建。重试沿用相同候选键，遇到已有对象后固定版本并全量回读。校验证明只对本次代次生效。原件 IO、HTTP 与模型操作全部位于登记事务外。
5. **事务二** [register](internal/uploads/transaction.go) 用一条连接上的同一个 pgx.Tx 重新锁定会话、写入模式、有效授权记录、批次绑定和候选证明，核对代次、指纹及暂存和正式对象版本。[contracts.Register](internal/contracts/register.go) 只接收调用方事务。新建在事务内写合同及建档审计，追加用租户和库条件锁合同，校验 latest_version_no。双方都受合同编号或合同版本唯一约束保护。重复内容复用原版本和任务，不覆盖人工字段。只有不同内容递增最新上传号，创建 pending 版本、queued / parse 任务、kind=index 的初始文档事件和上传审计。任务初始尝试数为 0，上限为 3。最后在同一事务写会话结果、正式版本、受理时间和派发终态。提交前再次检查委托、租约和代次。Go 无权修改已发布版本指针。
6. COMMIT 后核对主库结果再 ACK。前端每次查询重新授权并按业务 ID 联合读取版本、合同和任务。确认响应丢失用同一 ID 重查。出现连接异常或不明提交时绝不凭一次空查询判断失败，条件更新必须等待旧事务释放会话锁。已成功的结果不可被失败补偿覆盖。明确未提交的暂存缺失可补传同一摘要的文件。已提交操作即使暂存已清理仍可核对。文档就绪要求版本 ready 且任务 succeeded。Python Worker 负责保证晚完成的历史任务不会回退当前版本。

## 投递和恢复

- 5A 导入事件使用 `uploads.outbox`，文档沿用 `public.contract_outbox`。导入用短事务领取，15 秒租约，按领取代次和有效期标记。旧文档适配器沿用锁行到确认再提交。持久队列、持久消息、mandatory、5 秒确认时限，按 ID 核对退回和按序号核对 ACK。否定确认、退回、超时或回写失败时保留原 ID 重发。
- [消费者](cmd/import-worker/main.go) 每组 1 路，prefetch=1，手动确认。重复消息命中已提交结果或有效执行租约后结束。暂时失败按约 1、2、4 秒加抖动，持久化新事件和派发代次后才 ACK。4 次执行耗尽送各自 .dead，须核对原件、更新授权再重放。非法消息记录原因并拒收。主库不可用时关闭未确认订阅，按各组退避重新连接。
- [补偿扫描](internal/uploads/delivery.go) 处理租约超时、已发布超过 5 分钟仍未领取的当前代次、恢复暂停和等待前驱的记录。先核对回执与权限，保留操作键，旧代次不能落库。普通执行只从 RabbitMQ 领取。故障时保留暂存、候选及主库记录，禁止切换入口代为补交。

## 分片和历史组

[006.sql](migrations/006.sql) 仅添加列和表。旧清单及提交指纹没有新增的空字段。服务端先在短事务中记下每片不可变的范围和摘要，再用受限的 [MinIO 客户端](internal/storage/multipart.go) 写入分片。`ListParts` 与数据库核对。并发创建时只有选定的句柄会写入字节，其余空句柄由清理器按精确键回收。单路最多缓存一片。合并先抢占执行代次，30 秒后可重新核实接管。MinIO 已经合并但本地版本未持久化时，只认匹配随机尝试标记的对象。固定版本回读通过后才可登记。正式双份归档校验仍独立执行。

[历史组](internal/uploads/history.go) 在领取和业务事务中检查真实前驱回执、行修订、合同最新号、当前发布 ID、版本和任务状态。以合同锁串行化并发追加。首版建档后从数据库取得真实合同 ID，不接受单份客户端指定前驱。组内不把去重回执当成新版本。暂停或取消先按固定顺序锁住会话，更新批次状态、在途执行代次和控制审计。提交已获锁时以主库结果为准。分片、合并及取消后的清理留出 5 分钟缓冲，只回收未登记的过期暂存和已到清理条件的对象。

升级先暂停写入，迁移 006 后重授角色。将 [writer 策略](../../deploy/docker/staging-writer.json) 限于私有暂存桶指定前缀，包含读取固定版本和列举本次分片的权限。核验版本控制与完整性探针再恢复。回退到前三阶段时，先完成或取消未决分片和历史组、核对所有回执并阻断旧客户端重试这些批次，保留只读查询和审计记录。旧服务不能解释新状态及组依赖，禁止把这些会话交给旧服务继续处理。无需删除 006 或回退已发布合同。

## 资源与身份配置

| 选项 | 限制与用途 |
| --- | --- |
| `UPLOAD_DSN` | 直连合同主库，示例使用 postgres/contracts，API 会话池上限 5、批次管理池 3，Worker 单份池 3、批量池 2、补偿池 1，隔离 Relay 池 5，清理与盘点各 4。密码单独挂入 /run/secrets/pg。启动检查两组表。锁等待 3 秒，单 SQL 10 秒，事务内空闲 12 秒 |
| `CONTRACT_OIDC_ISSUER`、`CONTRACT_OIDC_AUDIENCE`、`CONTRACT_OIDC_JWKS_URL` | 与现有登录配置相同。隔离签发方仅指向独立 Keycloak |
| `CONTRACT_STORAGE_ROOT` | 与 Python 原件卷相同。需支持文件和目录同步、硬链接以及同 UID 读取。盘点挂只读卷 |
| `CONTRACT_MAX_UPLOAD_BYTES` | 默认 20 MiB，允许 1 KiB 至 50 MiB，Go 与 Python 取值应一致 |
| `UPLOAD_BUDGET_MIB`、`UPLOAD_STREAMS`、`UPLOAD_BATCH_STREAMS` | 默认暂存 2048 MiB，批量最多占四分之三。单份和批量默认各 1 路传输 |
| `UPLOAD_RPS` | 入口读、写、PUT 各默认 40 次/秒，清单另限读 15、写 10。按已验证租户和实际会话区分单份 40 次/秒、32 MiB/s 和批量 25 次/秒、8 MiB/s，允许单个最大文件的突发。429 提示退避 2 秒。进程额度不表示跨副本限额 |
| `CONTRACT_INDEX_QUEUE` | 默认合并到 contract.documents。拆分时 Go 和 Python 同时指定 contract.index，仅 stage=index 走该队列。失败路由到对应 .dead |
| `uploads.flow` | 每类独立准入、发布和消费开关。批量在途默认总计 4、每清单 2，按租户轮转。文档 queued/running 达 12 时暂缓批量发件，单份仍能推进 |
| `UPLOAD_SINGLE`、`UPLOAD_BATCH` | 仅值 1 开启对应入口，两项在 Go 和 Python 同步配置。关闭对应写入时 GET 仍能重查。数据库 writer 模式优先，页面配置不能越过服务器互斥 |
| `CONTRACT_UPLOAD_MANAGED` | Python 接入后置 1，数据库模式不可核实时拒绝写入。原数据库尚未安装函数、也未启用托管配置时保留旧单份流程 |
| `UPLOAD_NATIVE_SHA256` | 默认 off。仅对验证过的单次 PUT、指定版本组合显式设置 `minio-20241218-go-v7.4.1` 时尝试原生校验。复制路径关闭。隔离版本的 GetObjectVersion 策略不能单独保证固定版本，应用必须明确传入非空版本并检查返回值 |
| `UPLOAD_UPSTREAM` | Caddy 按路径精确匹配，隔离配置使用 uploads:8080。未配置时仍代理到 api:8000。其他 Python 路由与登录回调不变 |

当前服务用隔离内网中的 `contract-originals:9000`、`api:8000` 和 Go 监听端口 8080。生产域名、网络加密、凭据轮转与网关限制须在实际环境复核。API 读取 writer 和 pg，Import Worker 读取 archive、amqp 和独立 pg，Relay 读取 amqp 和独立 pg，清理读取 cleaner 和独立 pg，盘点读取 auditor 和独立 pg。它们不是管理凭据。

## 同库迁移与互斥回退

1. 如有旧实验分库，保持其卷与历史回执，先停止旧写入，再在只读副本按 tenant、actor、upload_id、合同、版本、摘要、大小和任务对账。已确认成功的操作不得重放。历史指纹与当前本地指纹不可混用。未决项不能用新请求键重新导入。旧分库中的业务数据不自动复制到新库，本次隔离库从空库建立。
2. 让原 Alembic 管理 public 的合同业务表，保留已应用的 [contract0008](../../backend/migrations/versions/contract0008_upload_receipts.py) 及历史记录。在同一 PostgreSQL 数据库按次序执行 [001 至 007](migrations/)。同一维护事务内应用 [roles.sql](roles.sql) 和 [async_roles.sql](async_roles.sql)，避免暴露旧的直接写权限。不要通过独立 upload_lab DSN、外部表或第二个连接登记。隔离样例 [db.sql](../../scripts/loadtest/db.sql) 使用预置的非登录迁移角色，所有权和登录凭据分开。其密码创建方法仅限实验环境。当前分支还需通过 [shared.sql](shared.sql) 安装 008，初始保留双表模式。
3. 授权函数固定 pg_catalog 搜索路径，显式限定 Schema，并取消 PUBLIC 执行权。非登录函数所有者仅对授权链具备读取和行锁所需列权限。upload_front 仅有会话、清单、授权及排队写权。登记写权由非登录组 upload_registrar 在 upload_app（第四阶段）和 upload_worker（异步）间互斥切换。upload_relay 只有领取、标记、读取路由所需字段和诊断权限。upload_cleanup 仅处理清理，upload_audit 只读。独立 Python 账号需授 uploads 的 USAGE、writer_mode(boolean) 及 Relay 的 flow_gate() 执行权。生产应用账号不得是所有者。

4. 同一个合同 MinIO 启用正式桶版本控制，另建私有 contract-staging 并启用版本控制。权限模板见[接收](../../deploy/docker/staging-writer.json)、[归档](../../deploy/docker/staging-archive.json)、[清理](../../deploy/docker/staging-cleaner.json)、[盘点](../../deploy/docker/staging-auditor.json)。管理员初始化脚本仅在隔离环境验证。接收账号无正式桶写权限，归档账号无正式删除权限。切换前核对原件目录和现有 Python 读取/恢复行为。
5. 在同步基线先验证原件、权限和委托。停止旧入口新写入，核对接收中、登记中、结果不明的操作及候选。用管理账号在合同主库执行 `psql -v target=paused -f services/go/switch.sql`，排空后执行同一脚本 `target=async`，再启用对应前端和两类消费者。模式行的共享锁与切换排他锁互斥。旧暂存会话没有委托就不派发。启用异步后 API 永久拒绝 /submit，发生故障不能换路。
6. 5A 先由 Python 独占文档发件。只读比对通过后将 `uploads.flow.document_owner` 从 python 改为 paused，停旧发布器并禁用拉起，核对未发、延迟及可能确认未写回的记录，再改 go。原 Python 文档消费者保持运行。交回 Python 时反向执行，确保所有 Go 实例都已停止发布该来源。模式锁等待在途旧表事务结束。
7. **暂停与回退** 可单独将 batch_admit、batch_publish、batch_consume 依次关停，单份对应 single_*。整体回退先停两类 admit，优先用现有 Worker 排空。确实不能执行的行由用户取消或撤销后逐项核对主库、文档任务、候选和租约。不得对未决派发直接改写状态。暂停后脚本拒绝带在途登记或有效异步派发切回同步。确认文档仍写兼容表，再用 `target=go` 恢复第四阶段程序、前端与权限，或满足旧流程条件后用 `target=legacy` 回到 Python。保留新会话的只读核对能力，不向旧实现重交。`resolve.sql` 仅供核对后的原同步超时记录。所有回退保留表、对象版本、队列和回执。

## 统一事件表与双读期

5B 将两个写入选择器放在 `uploads.event_sources`。它们决定提交到哪一张表，发布权仍由 `uploads.flow` 控制。Go 新二进制需要先安装 [008](migrations/008.sql)。在 007 的双表环境中由合同库管理员执行 `psql -X -f services/go/shared.sql`。脚本在一笔事务内按 `upload_migrator` 身份创建对象、收回临时权限并发放调用权限，重复执行保留选择器、已发布记录和在途事件。先在维护窗口检查表、函数所有者和锁等待。没有该迁移时，旧 Python 服务可继续用原表。

- 按需把非登录组 `upload_document_writer` 授予需要创建文档事件及查询积压的 Python 服务账号。生产身份应与表所有者分离，不能使用实验管理员。应用不持有切表权限。Go API 与 Worker 只用 `enqueue_import` 提交本事务产生的派发。只有当前登记角色能用 `enqueue_initial` 为本事务新建的任务发送初始事件。Python 通过 [outbox.py](../../backend/app/workers/outbox.py) 在任务事务里刷新状态并调用 `enqueue_document`。函数从任务、版本取租户，重试、OCR 复核、回收过期租约、错误路由和阶段切换均走此入口。旧版本回退需要的旧表授权保留，触发器拒绝写错表。
- `public.outbox_events` 以 `event_id` 唯一标识。`single` 和 `batch` 绑定会话、派发代次与死信标记，后者多带批次和行修订。`document` 绑定任务和 `index` 或 `failed`。类型化列不含任意路由、文件或用户令牌。初始事件与同一任务之后的合法重试具有不同 ID。发布器识别契约版本 1，隔离未知类型或版本并输出事件 ID。`uploads.import_events` 和 `uploads.document_events` 同时查看旧表和统一表，`shared` 表示实际来源。积压按未发、可见时间和租约分类，未来到期和确认未知都属于待核对项，不能再补一条。
- Relay 按到期时间在两张物理表中择取事件。统一表与旧导入表使用相同的短事务，条件更新领取代次，提交后再发布。过期或已被接管的确认不能写回。旧文档表保持原协议。消息路由以当前任务阶段为准。监控 `contract_event_backlog{source,kind,state}` 的 due、delayed、leased、expired、isolated，零行时该组合没有样本。`contract_event_oldest_seconds` 以相同维度给出到期、租用中和租约过期事件中最早一项的等待秒数。原 `contract_outbox_due` 合计各来源到期且尚未发布的文档事件，含在途及过期租约，排除隔离项。未知消息单独核对，不自动重放。

- 领取与写入确认按主库时间判断。主库时钟回拨到可投递时间之前时，确认不能回填成更早的时间。短租约保留未决状态，过期后按原事件 ID 重投。旧文档表回滚当次投递事务。Broker 可能已收到消息，消费者必须继续幂等。日志中出现负的 `lag_ms` 时核对服务、数据库和虚拟机时钟，并按同一事件 ID 复查确认。不要修改原始时间戳。
- 空轮询间隔为单份 10 毫秒、文档 50 毫秒、批量 100 毫秒。单份和文档先查到期候选，批量先检查开启状态和文档容量。若排队、执行中的文档任务数达到 `document_backlog_limit`，只查可发死信的部分索引。预查仅允许跳过本轮。领取时在事务内再次锁定开关，单份与文档按实际所在表检查租约或行锁。批量还须在调度锁内重新计算全局在途、每批额度和文档容量。死信不消耗处理额度，仍须遵守投递开关、到期时间和租约。

### 切换与撤回

1. 两个选择器初始都为 `legacy`。先更新 Go Relay、API、Import Worker 以及 Python 写入、指标与恢复程序。验证旧表能正常收发后，按上节把文档发布权交给 Go，核对所有旧实例退出。安装 008 不会主动切表。
2. 先停止相应新写入并等在途请求完成。用下列命令逐步切换，每一步都核对脚本末尾的分来源总数、未发、未来到期、租约和隔离清单。旧事件在原表投递。导入切换后先恢复单份和批量，验证导入写新表、文档写旧表。再暂停新登记、文档复核和重试，等在途 Worker 结束后单独切文档。写入函数在事务里共享锁定选择器，切表用排他锁。禁止跳过 paused 或在一个操作内同时切两个来源。暂停期间越过入口的写入将回滚。
3. 需要回退一类时，再对该来源执行 `paused`，核对后改为 `legacy`。保留双读和 Go Relay，按原 ID 排空已写入新表的事件。不得拷回旧表、改早到期时间、清空队列或删除旧适配器。若 Go 不可用，保持未发并告警。新表不再写文档且未发和租约均为零，才能按上节交回 Python。两类写入都回旧表、所有未决登记核明后，才允许回到同步模式。适配器的退役和历史清理需另行评审。

```powershell
psql -X -v source=import -v target=paused -f services/go/destination.sql
psql -X -v source=import -v target=shared -f services/go/destination.sql
psql -X -v source=document -v target=paused -f services/go/destination.sql
psql -X -v source=document -v target=shared -f services/go/destination.sql
```

```sql
SELECT * FROM uploads.event_sources;
SELECT * FROM uploads.event_backlog ORDER BY origin,kind,state;
SELECT event_id,kind,shared,available_at,lease_until,isolated_at FROM uploads.import_events
 WHERE published_at IS NULL OR lease_until IS NOT NULL;
SELECT id,kind,shared,available_at,lease_until,isolated_at FROM uploads.document_events
 WHERE published_at IS NULL OR lease_until IS NOT NULL;
SELECT event_id,event_type,schema_version,isolated_at,last_error FROM public.outbox_events
 WHERE isolated_at IS NOT NULL;
```

## 清理与盘点

云端从 v0.2.0 升级时单独安装 [009](migrations/009.sql)，参见[生产清理手册](../../docs/deployment/upgrade-021.md)。会话暂存有效期 24 小时，结果与请求键独立保留。用清理角色执行 `upload clean` 预览，`upload clean --apply` 按会话逐一回收，单次最多 500 项。过期待传或待提交先标记失效，异常接收超过 10 分钟才回收。跳过未决、活跃和隔离项。按完整随机键枚举未完成分片，按会话前缀枚举历史版本和删除标记。清理不动正式原件。处理更多数据时重复预览和执行。

用只读角色执行 `upload reconcile`。对每个已登记原件验证本地文件、正式对象固定版本及当前版本、大小、SHA-256 和任务，反向扫描符合对象命名约定的文件、版本与候选代次。输出 session、generation、version 与不可逆定位摘要，禁止输出原件路径。明确区分缺失、损坏、版本变化、不可用、旧临时文件、无人认领及需延后核对的对象。终态候选至少宽限 24 小时，再查一次主库排除引用和未决写入后才标为无引用。该命令不执行删除。正式处置需要单独的授权、复查和运维流程。Python 原件巡检和缺失恢复继续可用，已存在的损坏文件不可静默覆盖。
