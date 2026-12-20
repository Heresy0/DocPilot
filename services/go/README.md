# DocPilot 上传服务

此模块实现单文件接收、正式归档和前台批量导入。仓库里的 [HTTP 契约](../../api-contracts/uploads.md)、[隔离运行步骤](../../scripts/loadtest/README.md) 和[验收报告](../../docs/architecture/go-upload-results.md)分别面向客户端、联调和验收。第四阶段支持原生分片续传与按组迁移，仍采用前台同步登记。见[第四阶段验收](../../docs/architecture/go-resumable-results.md)。

```mermaid
flowchart LR
    Browser[合同档案页] --> Edge[Caddy]
    Edge -->|会话、文件、清单| Go[Go API]
    Edge -->|查询、下载、复核| Py[Python API]
    Go -->|仅原任务重试| Py
    Go -->|固定版本| Stage[(私有 contract-staging)]
    Go --> Exec[uploads.Executor.Execute]
    Exec -->|事务外 I/O| Disk[(共享原件卷)]
    Exec -->|条件写入和校验| Vault[(私有 contract-originals)]
    Exec -->|同一 pgx.Tx| DB[(contracts 数据库)]
    Py --> DB
    DB -->|contract_outbox| Relay[既有 Python Relay]
    Relay -->|contract.documents| Worker[既有文档 Worker]
    Worker -->|解析、复核后索引和发布| DB
```

## 调用边界

- [cmd/api](cmd/api/main.go) 组装连接池、身份校验、角色和 HTTP 入口。同一个二进制可以用独立的数据库和存储账号执行清理或只读对账。Go 模块的运行依赖见 [go.mod](go.mod)，没有 AMQP 依赖。
- [platform](internal/platform/identity.go) 只接受一份 Bearer 凭据。用现有 Keycloak 的 JWKS、RS256、签发方、受众、签发时间、生效时间及有效期核验身份。上下文只携带已验证的 sub 与截止时间。授权依据主库中的唯一主体绑定、有效用户和租户、有效合同库、个人授予或有效部门成员关系和编辑授权。公司可见不提供编辑权。发起人与租户还须和会话、批次一致。
- [imports](internal/imports/) 做清单映射和预检，按批次摘要确认有效行。行键、原始顺序、当前会话和行修订保存在 uploads.items。修正文件时锁定原会话和行，确认未受理且已经明确拒绝或过期，保留 uploads.revisions 关联。前端普通清单单路提交，历史清单最多两路且组内串行，服务端的接收和登记并发上限独立。浏览器不向 Python 发文件副本。
- [uploads](internal/uploads/submit.go) 的 HTTP 层负责请求、取消、并发、时限和响应。单份会话与批次行统一调用 [Executor.Execute](internal/uploads/execution.go)。它接收有效主体上下文和主库读取的会话，返回分类、错误码和核对过的结果。可直接联测，不需要构造 HTTP 请求。授权头仅在调用现有 Python 文档任务重试接口时转发至固定内网地址，禁止重定向。数据库、日志和任务均不保留 Token。
- [storage](internal/storage/) 负责按版本读取、格式安全检查、保存与核验原件、暂存清理、只读盘点。[contracts](internal/contracts/) 负责结构化字段、授权查询和业务 SQL。旧 Python Register、Lookup 和跨服务登记回执不参与运行。原 Python 合同查询、编辑、下载、OCR、任务重试、发布、检索链路继续工作。
- 后续后台消费者只能在另行实现有期限、可撤销的授权委托后调用单项执行逻辑。本轮没有事件格式、模拟消费者、后台调度或授权旁路。执行层不持有请求、响应对象或消息确认句柄。

## 原件和事务

1. 先核验权限和限制。在租户、发起人、请求键作用域保留会话，批次按行生成 `batch:<会话 UUID>`。同键复查规范化参数。一把短期事务级 advisory lock 串行处理暂存配额预留，按每次可能落库的对象版本保守计费。传输期间不持有该锁。成功接收后再锁授权链、保存实际 SHA-256、长度和不可替代的暂存版本。校验失败时仅更新当前传输代次。
2. [claim](internal/uploads/transaction.go) 在主库短事务中锁会话，检查写入模式、实时编辑权、规范化请求指纹及已确认批次的当前行修订。已受理操作优先返回原业务 ID，不受最新版本变化或暂存回收影响。指纹不含状态、时间戳和领取代次。新领取使用行修订比较并递增执行代次，活跃提交不能被抢占。
3. 释放连接后按指定版本读取暂存，流式写入独占临时文件，核对精确长度和整件摘要。校验文件名和 PDF 文件头。DOCX 检查 ZIP 成员、展开量、路径、加密、宏、内容类型与包关系，限制 4096 个成员、96 MiB 展开量、每份清单 1 MiB，拒绝 DTD。格式接收与可成功提取文本分开判定。先在同一授权合同中预查同摘要且字段兼容的历史版本，命中时免去新原件写入。
4. 新内容先持久化候选键和当前尝试代次。在共享原件卷内用随机文件名、同步写入和无覆盖硬链接落盘，重读本地摘要。正式对象使用 `contracts/v1/<去连字符租户 UUID>/<随机 32 位十六进制名>.<扩展名>`。通过条件 PUT 创建。重试沿用相同候选键，遇到已有对象后固定版本并全量回读。校验证明只对本次代次生效。原件 IO、HTTP 与模型操作全部位于登记事务外。
5. [register](internal/uploads/transaction.go) 用一条连接上的同一个 pgx.Tx 重新锁定会话、写入模式、有效授权记录、批次绑定和候选证明，核对代次、指纹及暂存和正式对象版本。[contracts.Register](internal/contracts/register.go) 只接收调用方事务。新建在事务内写合同及建档审计，追加用租户和库条件锁合同，校验 latest_version_no。双方都受合同编号或合同版本唯一约束保护。重复内容复用原版本和任务，不覆盖人工字段。只有不同内容递增最新上传号，创建 pending 版本、queued / parse 任务、kind=index 的初始 contract_outbox 和上传审计。任务初始尝试数为 0，上限为 3。最后在同一事务写会话结果、正式版本、受理时间，提交前再查主体有效期。Go 无权修改已发布版本指针。
6. COMMIT 后重新授权并按业务 ID 从主库联合读取版本、合同和任务。确认响应丢失用同一 ID 重查。出现连接异常或不明提交时绝不凭一次空查询判断失败，条件更新必须等待旧事务释放会话锁。已成功的结果不可被失败补偿覆盖。明确未提交的暂存缺失可补传同一摘要的文件。已提交操作即使暂存已清理仍可核对。文档就绪要求版本 ready 且任务 succeeded。Python Worker 负责保证晚完成的历史任务不会回退当前版本。

## 分片和历史组

[006.sql](migrations/006.sql) 仅添加列和表。旧清单及提交指纹没有新增的空字段。服务端先在短事务中记下每片不可变的范围和摘要，再用受限的 [MinIO 客户端](internal/storage/multipart.go) 写入分片。`ListParts` 与数据库核对。并发创建时只有选定的句柄会写入字节，其余空句柄由清理器按精确键回收。单路最多缓存一片。合并先抢占执行代次，30 秒后可重新核实接管。MinIO 已经合并但本地版本未持久化时，只认匹配随机尝试标记的对象。固定版本回读通过后才可登记。正式双份归档校验仍独立执行。

[历史组](internal/uploads/history.go) 在领取和业务事务中检查真实前驱回执、行修订、合同最新号、当前发布 ID、版本和任务状态。以合同锁串行化并发追加。首版建档后从数据库取得真实合同 ID，不接受单份客户端指定前驱。组内不把去重回执当成新版本。暂停或取消先按固定顺序锁住会话，更新批次状态、在途执行代次和控制审计。提交已获锁时以主库结果为准。分片、合并及取消后的清理留出 5 分钟缓冲，只回收未登记的过期暂存和已到清理条件的对象。

升级先暂停写入，迁移 006 后重授角色。将 [writer 策略](../../deploy/docker/staging-writer.json) 限于私有暂存桶指定前缀，包含读取固定版本和列举本次分片的权限。核验版本控制与完整性探针再恢复。回退到前三阶段时，先完成或取消未决分片和历史组、核对所有回执并阻断旧客户端重试这些批次，保留只读查询和审计记录。旧服务不能解释新状态及组依赖，禁止把这些会话交给旧服务继续处理。无需删除 006 或回退已发布合同。

## 资源与身份配置

| 选项 | 限制与用途 |
| --- | --- |
| `UPLOAD_DSN` | 直连合同主库，示例使用 postgres/contracts，API 池上限 8，清理与盘点各 4。密码单独挂入 /run/secrets/pg。启动检查两组表。锁等待 3 秒，单 SQL 10 秒，事务内空闲 12 秒 |
| `CONTRACT_OIDC_ISSUER`、`CONTRACT_OIDC_AUDIENCE`、`CONTRACT_OIDC_JWKS_URL` | 与现有登录配置相同。隔离签发方仅指向独立 Keycloak |
| `CONTRACT_STORAGE_ROOT` | 与 Python 原件卷相同。需支持文件和目录同步、硬链接以及同 UID 读取。盘点挂只读卷 |
| `CONTRACT_MAX_UPLOAD_BYTES` | 默认 20 MiB，允许 1 KiB 至 50 MiB，Go 与 Python 取值应一致 |
| `UPLOAD_BUDGET_MIB`、`UPLOAD_STREAMS`、`UPLOAD_COMMITS` | 默认暂存预算 2048 MiB、2 条接收流、1 路登记。按单副本配置，不表示跨副本共享限额 |
| `UPLOAD_RPS` | 读、写两组独立令牌桶各默认 40 次/秒，突发各 60。槽位或配额不足返回 429，提示 2 秒退避。Python 的租户查询额度继续有效 |
| `UPLOAD_SINGLE`、`UPLOAD_BATCH` | 仅值 1 开启对应入口，两项在 Go 和 Python 同步配置。关闭对应写入时 GET 仍能重查。数据库 writer 模式优先，页面配置不能越过服务器互斥 |
| `CONTRACT_UPLOAD_MANAGED` | Python 接入后置 1，数据库模式不可核实时拒绝写入。原数据库尚未安装函数、也未启用托管配置时保留旧单份流程 |
| `UPLOAD_NATIVE_SHA256` | 默认 off。仅对验证过的单次 PUT、指定版本组合显式设置 `minio-20241218-go-v7.4.1` 时尝试原生校验。复制路径关闭 |
| `UPLOAD_UPSTREAM` | Caddy 按路径精确匹配，隔离配置使用 uploads:8080。未配置时仍代理到 api:8000。其他 Python 路由与登录回调不变 |

当前服务用隔离内网中的 `contract-originals:9000`、`api:8000` 和 Go 监听端口 8080。生产域名、网络加密、凭据轮转与网关限制须在实际环境复核。API 读取 writer、archive 和 pg 三个挂载秘密，清理读取 cleaner 和独立 pg，盘点读取 auditor 和独立 pg。它们不是管理凭据。

## 同库迁移与互斥回退

1. 如有旧实验分库，保持其卷与历史回执，先停止旧写入，再在只读副本按 tenant、actor、upload_id、合同、版本、摘要、大小和任务对账。已确认成功的操作不得重放。历史指纹与当前本地指纹不可混用。未决项不能用新请求键重新导入。旧分库中的业务数据不自动复制到新库，本次隔离库从空库建立。
2. 让原 Alembic 管理 public 的合同业务表，保留已应用的 [contract0008](../../backend/migrations/versions/contract0008_upload_receipts.py) 及历史记录。在同一 PostgreSQL 数据库按次序执行 [001 至 006](migrations/) 并应用 [roles.sql](roles.sql)。不要通过独立 upload_lab DSN、外部表或第二个连接登记。隔离样例 [db.sql](../../scripts/loadtest/db.sql) 使用预置的非登录迁移角色，所有权和登录凭据分开。其密码创建方法仅限实验环境。
3. 授权函数固定 pg_catalog 搜索路径，显式限定 Schema，并取消 PUBLIC 执行权。非登录函数所有者仅对授权链具备读取和行锁所需列权限。upload_app 可执行授权函数，读写自己的上传表，在合同域只获得必要的列读取、建档、建版、任务、初始事件、审计插入和 latest_version_no 更新权限。无授权修改、原件删除、发布、文档重试更新及 Relay 标记权限。upload_cleanup 仅操作清理字段，upload_audit 只读。若 Python 使用独立非所有者账号，另授予 uploads 的 USAGE 和 uploads.writer_mode(boolean) 的 EXECUTE。Go 和 Python 运行账号不得是数据库所有者。
4. 同一个合同 MinIO 启用正式桶版本控制，另建私有 contract-staging 并启用版本控制。权限模板见[接收](../../deploy/docker/staging-writer.json)、[归档](../../deploy/docker/staging-archive.json)、[清理](../../deploy/docker/staging-cleaner.json)、[盘点](../../deploy/docker/staging-auditor.json)。管理员初始化脚本仅在隔离环境验证。接收账号无正式桶写权限，归档账号无正式删除权限。切换前核对原件目录和现有 Python 读取/恢复行为。
5. 先让所有旧 Python 写进程执行同一个数据库模式检查，停止可能绕过检查的旧实现。初始模式 legacy。切换由专用管理账号在合同主库运行 `psql -v target=paused -f services/go/switch.sql`。检查在途、历史未决与候选对象。排空后用相同脚本传 `target=go`。模式行共享锁与切换排他锁互斥。禁止从 legacy 直接跳到 go 或反向跳转。Go 模式明确禁用旧上传实现，不支持自动换路重试。
6. 回退先暂停新写入，保留 Go 的 GET 核对能力和原有文档 Relay、Worker。核对全部 receiving、submitting、unknown、legacy_pending，任一未决都阻止切换。领取执行最多 90 秒，2 分钟后允许按原操作核对接管。只有已经排空进程、确认主库没有登记、候选对象未被引用且旧回执不存在时，才在 paused 下逐个用 `psql -v upload=<会话 UUID> -f services/go/resolve.sql` 处理超时本地尝试。已成功项保持原状。临时对象仍有效则恢复 staged，已过期标记 expired。不能确认时保持暂停。
7. 排空后运行切换脚本传 `target=legacy`，保留 API 查询和数据库记录。核对原登录、旧客户端、下载、OCR、引用和当前版本。无需回退 Alembic、删除上传表、清空暂存桶、删卷或修改 Keycloak 绑定。恢复 Go 时重复暂停和核对步骤。存储优化可独立关掉并重新启用全量回读。

## 清理与盘点

会话暂存有效期 24 小时，结果与请求键独立保留。用清理角色执行 `upload clean` 预览，`upload clean --apply` 按会话逐一回收，单次最多 500 项。过期待传或待提交先标记失效，异常接收超过 10 分钟才回收。跳过未决、活跃和隔离项。按完整随机键枚举未完成分片，按会话前缀枚举历史版本和删除标记。清理不动正式原件。处理更多数据时重复预览和执行。

用只读角色执行 `upload reconcile`。对每个已登记原件验证本地文件、正式对象固定版本及当前版本、大小、SHA-256 和任务，反向扫描符合对象命名约定的文件、版本与候选代次。输出 session、generation、version 与不可逆定位摘要，禁止输出原件路径。明确区分缺失、损坏、版本变化、不可用、旧临时文件、无人认领及需延后核对的对象。终态候选至少宽限 24 小时，再查一次主库排除引用和未决写入后才标为无引用。该命令不执行删除。正式处置需要单独的授权、复查和运维流程。Python 原件巡检和缺失恢复继续可用，已存在的损坏文件不可静默覆盖。
