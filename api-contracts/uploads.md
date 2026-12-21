# DocPilot 上传与批量导入接口

通过同源 Caddy 使用 Keycloak 的 Bearer access token。浏览器不能指定租户、用户、凭据、文件系统路径、对象键或存储 URL。每次操作要求当前账号是发起人且仍有目标合同库的编辑权限。响应禁止缓存。文件引用仅使用会话、合同、版本和任务标识。

## 接收一个文件

1. 调用 `POST /api/uploads`，使用 JSON 和 `Idempotency-Key`。键长 8 至 100，只允许 ASCII 字母、数字、下划线和连字符。客户端可用随机 UUID。键作用域为租户和发起人，规范化参数一致时返回原会话，变更参数返回 409。单份路径向已有档案追加版本，空档案的期望版本为 0。带首版建档由下文的批量确认产生会话。
2. 对处于 `waiting` 的会话调用 `PUT /api/uploads/{id}/content`。正文为单个文件的二进制内容，必须带准确的 Content-Length。文件名不得包含路径，格式限 PDF 或 DOCX。超过服务上限返回 413。服务流式计算 SHA-256，提供可选的 64 位十六进制 sha256 时需匹配。观察到 `staged` 表示暂存完成，尚未创建业务版本。不能重新 PUT 替换已确认的暂存对象。
3. 暂存完成后核对会话和摘要，经本人确认再授权并请求排队。依据 `GET /api/uploads/{id}` 区分文件、登记和文档结果。超时保留原会话和操作键。

申请示例使用合成标识。

```json
{
  "target": {
    "library_id": "10000000-1111-4111-8111-111111111111",
    "contract_id": "20000000-2222-4222-8222-222222222222",
    "expected_version_no": 0,
    "fields": {
      "party_a": "示例公司",
      "amount": "1300.50",
      "currency": "CNY",
      "signed_on": "2026-01-01",
      "expires_on": "2027-01-01"
    }
  },
  "filename": "example.pdf",
  "size": 1024
}
```

金额以非负十进制字符串传递，整数部分最多 16 位，小数最多 2 位有效精度，必须同时提供三位大写币种。日期为公历 YYYY-MM-DD，到期日不能早于签署日。party_a 和 party_b 各限 200 个字符，字段可省略。expected_version_no 对应 latest_version_no，和当前生效版本号意义不同。

申请成功会返回 max_upload_bytes。会话包含 id、spec、state、expires，暂存后带 sha256。过期键仍然指向原操作。错误体包含 code、detail、request_id 和 retryable。401 需重新登录，403 表示本地身份或租户不可用，404 也用于隐藏不可见对象，409 表示参数、状态、目标或写入模式冲突，413 表示超限，422 表示格式或内容不合规，429 需遵从 Retry-After 退避，503 表示依赖或核验暂不可用。遇到传输中断先 GET，waiting 或 parts 需要提供原件。

## 分片与断点续传

整件和分片使用同一会话、总量配额、权限及失效时间。单份申请或批次文件描述须先提供整件 `sha256` 才能分片。浏览器按 1 MiB 流式计算摘要，大于 5 MiB 自动走分片。上限仍由服务配置决定且最多 50 MiB。分片与整件不能交替覆盖。下表路径相对 `/api/uploads/{id}`。

| 请求 | 语义 |
| --- | --- |
| `GET /parts` | 返回 `state,size,sha256,part_bytes,parts,missing`。每个已核实的分片给出 `number,start,size,sha256`。`missing` 为需补传的序号数组。已合并时两数组可为空，必须检查状态 |
| `PUT /parts/{n}` | 从 1 编号，可乱序，除末片外每片 5242880 字节。二进制体须带准确的 Content-Length、Content-Range 和 64 位十六进制 X-Part-SHA256。成功 200 返回单片描述，相同内容可重放。错误范围或校验失败 422，超过本片长度 413，已绑定不同内容 409 |
| `POST /complete` | 空正文。服务端核对全部分片、合并、锁定对象版本并流式重算整件摘要。缺片或并发冲突 409，限流 429，整件不符 422。成功 200 返回会话，首次成功进入 `staged`。重放返回已有结果 |
| `POST /cancel` | 空正文，仅单份。未受理的可取消操作变成 `cancelled`，重复取消或已受理返回当前结果。取消不删除已登记版本 |

例如长度为 5242892 的文件，第二片传 12 字节，请求头为 `Content-Range: bytes 5242880-5242891/5242892`。重连、刷新或重新登录先 GET 原会话。`parts` 时核对同一原件的文件名、长度和整件摘要，再按服务端与 MinIO 核实的 `missing` 补传。`merging` 时优先核对或重试 complete，遇到正在合并的代次等待后再查。存储端提前回收未合并分片时，原会话会要求重新补齐全部缺片，既有片号的内容绑定保留。不可根据 ETag、自报摘要或分片列表为空直接判定成功。请求超时不切换会话。网页的暂停只中止本地请求，关闭对话框保留同一标签页的恢复提示。只有“取消本次上传”发起服务端取消。

合并中断后，只有分片句柄已失效、存储端明确返回整件不存在、合并租约已过期且当前修订仍有权限时，服务端才会将原会话恢复至 `parts` 并返回 409。此时应重新 GET 同一会话，核对整件摘要并按 `missing` 补传。仍为 `merging` 时不得直接补传。存储超时、拒绝访问、删除标记和已锁定的对象版本均不会触发重置。

## 单份授权、排队和结果核对

以下路径相对于 `/api/uploads/{id}`。单份不需要批次。服务端按会话来源分流，拒绝请求中的用户、队列、优先级、代次及未知字段。单份操作若带 `Idempotency-Key`，须与申请时一致。批次行使用后文的清单接口。异步 API 直连或通过网关调用旧 `POST /submit` 均返回 409。恢复第四阶段需要单独切换二进制和写入模式。

| 请求 | 正文和结果 |
| --- | --- |
| `POST /delegation` | `{"confirm":true,"sha256":"<实际整件摘要>"}`。完整暂存、核对目标和文件后才可确认。200 返回 upload_id、delegation_id、expires、registration、status_url。同一有效委托重复确认不会延长两小时期限 |
| `POST /dispatch` | `{"delegation_id":"<委托 UUID>"}`。202 表示派发决策已经持久化，Location 与 status_url 指向会话。重复提交读取同一操作的进度 |
| `POST /revoke` | 与 dispatch 相同的正文。200 表示已核对指定委托。登记前撤销会使执行代次失效，已提交的版本、任务和回执保留 |
| `POST /replay` | 仅在自动重试耗尽后使用。撤销旧委托也不会解除重放确认要求。核对原件和原因，重新确认委托，再带 `{"confirm":true,"delegation_id":"<新委托 UUID>"}` 提交。202。沿用原操作键和类别，旧消息不能覆盖新代次 |
| `GET /api/uploads?library_id={库 UUID}&contract_id={合同 UUID}` | 从合同详情「我的上传」恢复。返回 `{"upload_ids":[…]}`，仅含发起人仍可编辑的该合同最近 10 次有效单份会话。逐项 GET 获取进度，未受理时可返回仍有效的 delegation_id |

例如首次成功排队。前端此时显示「已排队」。没有 receipt。

```json
{
  "upload_id": "50000000-5555-4555-8555-555555555555",
  "delegation_id": "60000000-6666-4666-8666-666666666666",
  "registration": "queued",
  "status_url": "/api/uploads/50000000-5555-4555-8555-555555555555"
}
```

响应丢失先 GET 原会话。已排队或正在处理时退避轮询，单份从 350 ms 逐步增至 12 s，批次最长 15 s。仍为 staged 时核对有效委托后按同一操作重试。停止或委托到期时需用户重新确认。前端对可重试的 429 最多重试两次，先等 2 秒再等 4 秒。禁止换键、改走同步入口或因关闭页面自动续期。

| 返回字段 | 含义 |
| --- | --- |
| transfer | waiting 等待原件，receiving 正在上传，failed 表示内容在接收时被拒绝，staged 曾完成暂存，expired 已失效。回收已受理文件的临时副本不会改变其传输历史 |
| registration | pending 待授权或排队，queued 已排队，blocked 等待前驱，paused 暂停，submitting 正在归档登记，retry 已安排重试，stopped 需重新授权，dead 自动重试耗尽，unknown 必须核对，rejected 已拒绝，quarantined 完整性异常需人工核对，accepted 已在主库提交 |
| document | none 未登记，processing 处理中，awaiting_review 等待人工复核，failed 文档任务失败，ready 版本和任务均成功 |
| state | 兼容原客户端。会话保留细分执行状态，批次行另提供用于筛选的汇总状态 |
| receipt | 合同、版本及任务 ID 与业务版本号固定。reused 标识是否复用，state、task 和 current 每次按真实业务表重查 |

例如新版本刚登记时，响应中包含以下字段。

```json
{
  "state": "accepted",
  "transfer": "staged",
  "registration": "accepted",
  "document": "processing",
  "receipt": {
    "contract_id": "20000000-2222-4222-8222-222222222222",
    "version_id": "30000000-3333-4333-8333-333333333333",
    "task_id": "40000000-4444-4444-8444-444444444444",
    "number": 1, "reused": false, "current": false,
    "state": "pending", "task": "queued"
  }
}
```

### 消息及提交边界

- `uploads.Executor.Consume` 在主库验证事件、代次和操作后调用 [Execute](../services/go/internal/uploads/execution.go)。只有 Worker 可以领取。它没有 HTTP 上下文、用户令牌或服务账号代填的用户身份。授权记录绑定主体摘要、租户、发起人、合同库、目标、动作、业务键、文件摘要、指定暂存版本，批次还绑定清单和行修订。排队、领取和正式登记都复核实时身份与编辑权。
- 派发与导入事件一起提交。`contract.import.single` 的 JSON 只含 schema_version、event_id、session_id、dispatch_generation。`contract.import.batch` 另含 batch_id、item_revision。导入契约版本为 1。发布重试沿用事件 ID，业务重试增加派发代次和事件 ID，接管另增执行代次。每次修正行都换会话。批次操作键为 `batch:<会话 UUID>`。
- 正式归档在业务事务外完成。第二次业务提交原子保存合同变更、版本、任务、文档事件、审计、回执和派发终态。复用已有版本不会重复创建任务和初始事件。只在 `registration=accepted` 且有回执时显示「已受理」，`document=ready` 时该版本可检索，当前生效版本另看 current。
- 文档事件沿用 `message_id=事件 UUID` 和 `{"task_id":"40000000-4444-4444-8444-444444444444","kind":"index"}`。新任务从 parse 开始，按实际任务阶段选择 contract.documents 或可选的 contract.index，failed 路由到相应 .dead。复核、重试和阶段交接可以为同一任务产生新事件。执行结果不随消息重复投递而重复。

### 切换事件存储时的行为

统一事件表沿用原 HTTP、RabbitMQ 契约和状态字段。导入和文档写入由服务端分别选择。每次派发只在一个来源记录事件，旧事件保留原 ID 和可投递时间。业务重试会分配新事件，发布结果不明按同一事件 ID 重投。文档消息的 `message_id` 为事件 ID，正文只有 `task_id` 与 `kind`。`kind=index` 时按照投递时的当前阶段选择 `contract.documents` 或配置的 `contract.index`，`failed` 使用对应死信队列。客户端不能选择数据表、事件版本或队列。

切表期间未能创建导入事件的派发请求返回 503，单次选择中的排队记录一起回滚。文档写入暂停时，OCR 复核或 `POST /api/contract-tasks/{task_id}/retry` 返回 503 和 `Retry-After`。先按原 ID 重查，等待恢复后再使用原会话、当前行修订或原任务继续。重复重试已排队的任务返回 409。只要已经登记，文档投递延迟不改变登记回执。

## 批量预检与确认

`POST /api/imports?limit=100` 使用 JSON 和单独的 `Idempotency-Key`。清单必须属于同一可编辑合同库。预检保存批次、行和错误，不创建合同。下面两行示例中的 UUID、大小和编号仅供说明。

```json
{
  "library_id": "10000000-1111-4111-8111-111111111111",
  "csv": "row_key,mode,filename,number,title,kind,contract_id,expected_version_no,party_a,party_b,amount,currency,signed_on,expires_on\nR001,create,a.pdf,DEMO-001,设备采购协议,procurement,,,示例甲公司,示例乙公司,12000.00,CNY,2026-01-01,2027-01-01\nR002,append,b.docx,,,,20000000-2222-4222-8222-222222222222,2,示例甲公司,示例丙公司,,,,\n",
  "files": [
    {"filename": "a.pdf", "size": 1024},
    {"filename": "b.docx", "size": 5632}
  ]
}
```

- CSV 须为 UTF-8，可含 BOM。表头及顺序须满足其中一种模板，最多 256 KiB、100 行数据、100 份文件。请求体最多 1 MiB，单个清单的有效文件总量不超过 1 GiB。预检按有效行估算暂存需求，确认和修正时按实际保留量重新检查配额。不足返回 429，修正后超过批次上限返回 413。重复请求仍可查询原操作。
- 行键 `row_key` 由 1 至 64 个 ASCII 字母、数字、下划线或连字符组成，批内唯一。文件只按唯一文件名精确匹配，可附 `sha256`。不接受路径、ZIP、URL、多余文件或重复文件条目。
- `create` 只填新建信息，编号最多 100 字、标题最多 200 字，类型为 `procurement`、`service`、`sales`、`lease`、`license`、`confidentiality` 或 `other`。编号在租户内唯一。与其他库的编号冲突仅返回冲突提示，不返回该库信息，也不会转为追加。
- `append` 只填合同 ID 与非负的最新上传版本号。页面按本库完整编号选取目标时，可以将这两列同时留空并在请求中加入 `"targets":[{"row_key":"R002","contract_id":"20000000-2222-4222-8222-222222222222","expected_version_no":2}]`。选择必须对应唯一的空白追加行，不能覆盖 CSV 中已有的值。预检和登记均检查目标，禁止以公司名、文件名推断合同。
- 可选版本字段的空值按缺失处理，金额 CSV 语法最多两位小数。除下文历史组以外，一个批次每个目标最多一行。相同请求键须复用原始库、CSV、文件清单与回填选择，包括顺序。重复预检返回原批次，内容变化返回 409。
- 表头、编码、结构、重复行键或不明文件映射错误会退回整批。能定位的行错误在 `items[].issue` 返回。跨库或不可见目标统一提示 `invalid_target`。库内编号或版本冲突为 `number_conflict`、`version_conflict`，登记时竞争失利为 `target_conflict`。这些情况应由用户核对后重新预检。
- 缺件为 `missing_file`。重复文件名、重复目标为 `duplicate_filename`、`duplicate_target`。元数据错误为 `invalid_mode`、`invalid_create`、`invalid_append`、`invalid_fields`、`invalid_file` 或 `too_large`。预检失败行不会分配上传会话。

响应包含 `id`、`library_id`、`digest`、`confirmed`、`items` 和进度。使用 `POST /api/imports/{batch}/confirm?limit=100`，正文为 `{"digest":"<预检响应原值>"}`。至少要有一个有效行。确认事务为所有有效行一次性保留配额、分配会话并绑定修订。重复确认只读取已有批次。确认后浏览器对各行 upload_id 使用整件 PUT 或分片，初始修订为 1。尚未传完的文件需要重新选择。

### 批次授权与派发

下列四个入口均使用 `POST /api/imports/{batch}/…`，正文上限 64 KiB。每次选 1 至 100 个不同的有效行，可只处理某个子集。先核对 digest、upload_id、revision 和 sha256，再将本人确认的行提交给 `delegations`。

```json
{
  "confirm": true,
  "digest": "<预检返回的清单摘要>",
  "items": [
    {"upload_id":"50000000-5555-4555-8555-555555555555","revision":1,"sha256":"<整件摘要>"}
  ]
}
```

授权成功返回 200。按 upload_id 关联返回的 delegation_id，提交到 `dispatch`。`revoke` 采用同一正文。`replay` 需要新授权且在外层另带 `"confirm":true`。

```json
{
  "digest": "<预检返回的清单摘要>",
  "items": [
    {"upload_id":"50000000-5555-4555-8555-555555555555","revision":1,"delegation_id":"60000000-6666-4666-8666-666666666666"}
  ]
}
```

响应含批次 id、status_url、items。授权或撤销为 200，派发或重放为 202 且 Location 指向该批次。各项沿用单份响应结构，按 upload_id 关联。清单绑定、权限、委托或修订核验失败时整次选择回滚。查看各项 registration，等待前序的行只保留 blocked，尚未创建导入消息。重新登录可从「找回批次」读取结果。当前行仍有有效委托时返回 delegation_id，发起人可单独撤销该行。暂停期间也可撤销，恢复批次不会自动重启已撤销的行。

## 历史版本迁移

原 14 列 CSV 继续有效。需要逐版导入时，在末尾**同时**添加 `group_key,version_order`。普通行留空两列。组标识使用 1 到 64 个 ASCII 字母、数字、下划线或连字符。顺序按组从 1 连续递增，以 CSV 出现顺序为准。不同组可交错。顺序是组内序号，实际版本以主库为准。

```csv
row_key,mode,filename,number,title,kind,contract_id,expected_version_no,party_a,party_b,amount,currency,signed_on,expires_on,group_key,version_order
N1,create,n1.pdf,LAB-N,示例,service,,,,,,,,,N,1
N2,append,n2.pdf,,,,,1,,,,,,,N,2
N3,append,n3.docx,,,,,2,,,,,,,N,3
E1,append,e1.pdf,,,,20000000-2222-4222-8222-222222222222,5,,,,,,,E,1
E2,append,e2.pdf,,,,20000000-2222-4222-8222-222222222222,6,,,,,,,E,2
```

新档首行 create，后续 append 留空合同 ID，`expected_version_no` 从 1 递增，由服务器从前行真实回执解析目标。已有档案每行都指定同一合同 ID，从该档案的实际最新上传号开始递增。组内目标变化、跨组重复目标、跳号、倒序或同内容复用冲突不能推进。前版尚未受理、未就绪、未发布为当前版本或审查失败时，后行保持 `blocked`。已暂存文件无需重传。复核、修正或重试后刷新批次，按数据库结果继续。

批次 `status` 为 `active`、`paused` 或 `cancelled`。确认后向 `/api/imports/{batch}/pause`、`/resume`、`/cancel` 发送空 POST。暂停保留已传分片和回执，继续前重新核对权限。取消后不可继续，已受理行和文档处理仍保留。`GET /api/imports/{batch}/failures.csv` 只向仍有编辑权的发起人提供当前失败行，UTF-8 BOM，列为 `row_key,filename,code,action`。去除控制符并保护可能被表格软件当成公式的前缀。清单不含存储路径、凭据或原件内容。

## 批次查询和恢复

| 请求 | 结果 |
| --- | --- |
| `GET /api/imports?offset=0` | 仅显示本用户仍可编辑的批次，按创建时间倒序，每页最多 20 项。此列表只提供批次元数据 |
| `GET /api/imports/{batch}` 或 `GET /api/imports/{batch}/items` | 可传入 state、offset、limit。明细默认 25 行，上限 100 行，按原清单顺序。next 为同一筛选下的下一页偏移量，末页不返回。更改筛选应从 0 开始 |
| `POST /api/imports/{batch}/items/{row_key}/retry` | 要求已确认，必须提供当前 revision，返回更新后的单行。旧修订返回 409。文件修订与任务重试的处理见下文 |

汇总的 `total`、`counts`、`bytes`、`registered`、`checked` 始终针对整个获授权的批次。bytes 统计当前行修订中 transfer 为 staged 的文件字节数，含已受理后回收暂存的行，实时网络百分比由浏览器显示。每行只计入一个分类。各行同时给出独立的 transfer、registration、document，已受理行按当前版本和任务状态汇总。等待人工复核不计入失败，复用不额外增加总数。状态不明时不可当作已成功或未登记。

| 行级 state 或 issue | 操作 |
| --- | --- |
| waiting / receiving | 等待传输完成，确认 waiting 后才对原会话重传 |
| staged / queued / submitting / retry / unknown | 用原 ID 查询。仅 staged 且确认授权后请求排队，其他状态无需重复提交 |
| blocked / paused | 等前一版正式发布或由发起人恢复批次，继续前复核权限和修订 |
| failed 且 delegation_stopped 或 delivery_failed | 前者重新授权后 dispatch，后者确认新授权后 replay。已取消批次不可重放 |
| processing / ready | 已登记。按 receipt.task_id 查询任务，按 contract_id、version_id 固定原件与引用 |
| awaiting_review | 到现有 OCR 复核入口，保留旧生效版本直至发布 |
| failed 且 task_failed | 以 `{"revision":1}` 重试已有文档任务。Go 只向现有 Python 重试接口转交当前授权，任务已排队或完成时仅刷新 |
| failed 且 invalid_content 或 expired | 以 `{"revision":1,"file":{"filename":"b.docx","size":6144}}` 确认同名修正件，可附摘要。新修订为 2，原修订与旧会话保留。对返回的新 upload_id 再传文件 |
| failed 且 integrity_check | 已隔离，交由运维核对两份原件，禁止替换或自动清除 |
| 401 / 403 / 404 或无法重新授权 | 停止上传并隐藏明细。重新登录或恢复授权后再查询原批次 |

所有上传路径只面向已认证的当前用户。无公开存储地址、浏览器直传凭据、Python 登记回执查询或面向浏览器的消息队列入口。数据库写入模式与各入口开关的操作见[归档与回退说明](../services/go/README.md)。
