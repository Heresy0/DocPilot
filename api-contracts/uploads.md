# DocPilot 上传与批量导入接口

通过同源 Caddy 使用 Keycloak 的 Bearer access token。浏览器不能指定租户、用户、凭据、文件系统路径、对象键或存储 URL。每次操作要求当前账号是发起人且仍有目标合同库的编辑权限。响应禁止缓存。文件引用仅使用会话、合同、版本和任务标识。

## 接收一个文件

1. 调用 `POST /api/uploads`，使用 JSON 和 `Idempotency-Key`。键长 8 至 100，只允许 ASCII 字母、数字、下划线和连字符。客户端可用随机 UUID。键作用域为租户和发起人，规范化参数一致时返回原会话，变更参数返回 409。单份路径向已有档案追加版本，空档案的期望版本为 0。带首版建档由下文的批量确认产生会话。
2. 对处于 `waiting` 的会话调用 `PUT /api/uploads/{id}/content`。正文为单个文件的二进制内容，必须带准确的 Content-Length。文件名不得包含路径，格式限 PDF 或 DOCX。超过服务上限返回 413。服务流式计算 SHA-256，提供可选的 64 位十六进制 sha256 时需匹配。观察到 `staged` 表示暂存完成，尚未创建业务版本。不能重新 PUT 替换已确认的暂存对象。
3. 调用 `GET /api/uploads/{id}` 获取当前状态，使用 `POST /api/uploads/{id}/submit` 空请求体提交同一操作。不要把登记超时作为新建会话或切换入口的依据。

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

## 同步登记和结果核对

`POST /api/uploads/{id}/submit` 不接收文件、目标或字段。HTTP 适配器验证请求及调用者，限制同时登记数并设置 90 秒执行时限。会话 ID 确定操作，若另传 Idempotency-Key，必须等于申请时的键。成功及成功重放都返回 202 和当前会话。客户端收到 202 时，主库已经提交本次登记或复用结果。新版本还要等待现有文档 Worker 处理，能否检索需继续看 document 和 current。确认批次或仅完成暂存不会触发后台归档。

单份与批量逐行共用同一进程的并发名额。默认同时传输 2 份、归档登记 1 份，实际值由 UPLOAD_STREAMS 和 UPLOAD_COMMITS 决定。已受理会话的重查不占新登记名额。名额已满直接返回 429，响应头为 `Retry-After: 2`。普通批次浏览器每次推进一行，多个历史组最多两路，组内按版本串行。对同一会话的 content 和 submit 分别仅在明确收到 429 时最多再试两次，先等 2 秒，再等 4 秒。网络中断、超时或返回状态不明时先按原 ID 查询，不自动换键、改入口或重传。统计延时按一次原操作合并各次尝试和实际等待。

| 返回字段 | 含义 |
| --- | --- |
| transfer | waiting 等待原件，receiving 正在上传，failed 表示内容在接收时被拒绝，staged 曾完成暂存，expired 已失效。回收已受理文件的临时副本不会改变其传输历史 |
| registration | pending 等待提交，submitting 执行中，unknown 必须核对，rejected 已拒绝，quarantined 完整性异常需人工核对，accepted 已在主库提交 |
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

### Go 单项入口

[Executor.Execute](../services/go/internal/uploads/execution.go) 接收调用者控制时限的 context.Context 和主库读取的 uploads.Session，返回 Result。上下文必须含已有 Keycloak 中间件验证的有效主体。函数不接收 Request、ResponseWriter 或 Token。单份和批次行都走该入口，受理后立即返回，解析与发布独立进行。

- Result.Outcome 区分 accepted、reused、conflict、rejected、unauthorized、retryable、unknown 和 quarantined。只有前两者返回成功会话。HTTP 适配器使用 Code 映射错误。
- 提交指纹包含发起者、租户、会话 ID、业务操作键、批次行修订、规范化目标与字段、文件信息、暂存键、暂存版本及实际摘要。单份键由客户端给出，批次操作键为服务端生成的 `batch:<会话 UUID>`。同一行可有多个历史修订，每次修正都会换会话。执行代次随状态更新，独立于行修订和业务版本号。
- 在事务中锁定会话，核对权限、指纹和当前行绑定。若已成功，按原业务 ID 查询当前状态。若仍在提交或结果不明，仅在主库取得行锁并核对代次后才能重试。主动执行时限短于 2 分钟的过期接管阈值。旧执行者不能写回新结果。断开客户端后用独立的 6 秒窗口有条件地记录失败状态。
- 新版本的初始文档任务为 queued / parse。初始事件 `public.contract_outbox.id` 独立生成 UUID，关联 task_id，kind 为 index。现有 [Python Relay](../backend/app/workers/broker.py) 将该 UUID 写到 message_id，正文例如 `{"task_id":"40000000-4444-4444-8444-444444444444","kind":"index"}`。同一事件重投保留 ID。复核或重试可产生关联同一任务的新事件。HTTP 回执只给用户可见的业务 ID。复用不追加初始事件。
- 第五阶段需要先独立实现有期限、可撤销的委托校验，然后才能让后台执行者提供合法的执行身份。当前仅允许已认证用户前台逐项提交，不能用消息中的用户 ID 替代授权。没有后台队列、消费者或导入 Outbox。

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

响应包含 `id`、`library_id`、`digest`、`confirmed`、`items` 和进度。使用 `POST /api/imports/{batch}/confirm?limit=100`，正文为 `{"digest":"<预检响应原值>"}`。至少要有一个有效行。确认事务为所有有效行一次性保留配额、分配会话并绑定修订。重复确认只读取已有批次。确认后浏览器逐项对 `upload_id` 调用相同的 PUT 和 submit。关闭页面后已登记任务继续，未上传文件需返回页面重新选择。初始修订为 1。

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
| staged / submitting / unknown | 先按 upload_id 核对主库，再提交原会话。进行中的操作不抢占 |
| processing / ready | 已登记。按 receipt.task_id 查询任务，按 contract_id、version_id 固定原件与引用 |
| awaiting_review | 到现有 OCR 复核入口，保留旧生效版本直至发布 |
| failed 且 task_failed | 以 `{"revision":1}` 重试已有文档任务。Go 只向现有 Python 重试接口转交当前授权，任务已排队或完成时仅刷新 |
| failed 且 invalid_content 或 expired | 以 `{"revision":1,"file":{"filename":"b.docx","size":6144}}` 确认同名修正件，可附摘要。新修订为 2，原修订与旧会话保留。对返回的新 upload_id 再传文件 |
| failed 且 integrity_check | 已隔离，交由运维核对两份原件，禁止替换或自动清除 |
| 401 / 403 / 404 或无法重新授权 | 停止上传并隐藏明细。重新登录或恢复授权后再查询原批次 |

所有上传路径只面向已认证的当前用户。无公开存储地址、浏览器直传凭据、Python 登记回执查询或后台导入接口。数据库写入模式与各入口开关的操作见[归档与回退说明](../services/go/README.md)。
