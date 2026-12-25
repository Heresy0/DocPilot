# 上传隔离验收

在本工作树根目录运行。所有命令仅适用于本机合成数据。参考[服务与切换说明](../../services/go/README.md)、[接口](../../api-contracts/uploads.md)、[前三阶段基线](../../docs/architecture/go-upload-results.md)和[第四阶段结果](../../docs/architecture/go-resumable-results.md)。不要用仓库根目录的默认 Compose 或正式服务验证。

## 先选入口

以下三条命令只列出当前探针或检查离线逻辑，无需登录、启动容器或初始化实验。

```powershell
python -B scripts/loadtest/async_checks.py --list
python -B scripts/loadtest/test_mixed.py
python -B scripts/loadtest/async_analysis_test.py
```

| 目的 | 入口与注意事项 |
| --- | --- |
| 初始化、环境自检 | [lab.py](lab.py) 和 [environment.py](environment.py)，已有实验跳过初始化 |
| 异步回归和权限检查 | [async_checks.py](async_checks.py)，按下方 5A 或 5B 选择参数。MinIO、AMQP 和 Chrome 由运行器直接调度 |
| 暂存、分片与历史修订专项 | [resumable.py](resumable.py)、[parts_recovery.py](parts_recovery.py)、[history_retry.py](history_retry.py)。分片恢复会中断隔离上传服务 |
| 清单和容量边界 | [batch_faults.py](batch_faults.py)、[limits.py](limits.py)、[quota.py](quota.py)。配额实验会执行清理，需单独的空闲实验 |
| 清理专项 | [stage_check.py](stage_check.py) 使用本轮 stage1 样本，[parts_cleanup.py](parts_cleanup.py) 使用指定的分片样本。这两项会访问暂存对象，执行前核对样本归属 |
| 百份回归 | [batch.py](batch.py) 保留造数和复核命令。[async_hundred.py](async_hundred.py) 从合成样本发起异步登记和逐行对账 |
| 性能与盘点 | [async_benchmark.py](async_benchmark.py) 采样，[async_ledger.py](async_ledger.py) 核对清单，[async_report.py](async_report.py) 汇总，[async_inventory.py](async_inventory.py) 复核事件和原件 |
| 投递切换与回退 | [relay_handover.py](relay_handover.py)、[shared_handoff.py](shared_handoff.py)、[async_rollback.py](async_rollback.py) 分别验证 Relay 交接、事件表切换与同步回退 |

## 环境边界

[lab.py](lab.py) 固定使用本机 Docker Desktop 的 desktop-linux 上下文、项目 `dp-async-f6b8572`、工作树的 `tmp/go-reg-lab/lab.env`、显式的四个 Compose 文件和 local-oidc、local-redis、hybrid-fixture 三个 profile。上传覆盖文件是 [compose.upload-lab.yaml](../../deploy/compose/compose.upload-lab.yaml)。只有前端和 Keycloak 映射到回环端口 31842、31843。Go、Python、数据库、合同 MinIO、RabbitMQ、Redis、Milvus、etcd、向量存储 MinIO 和模型替身位于内部网络。原有文档 Worker 在隔离环境套用 [profile_documents.py](profile_documents.py) 记录向量调用与 Milvus 的耗时、调用数、字节数，不产生新的服务。

- 先确认独立项目名、卷、网络与端口没有被别的工作树占用。脚本会启停这个项目的单个服务，注入数据库触发器、修改合成账号权限和生成损坏测试对象。不得指向共享数据库、真实身份或已有业务卷。请串行执行各组。
- 本机使用 Go 1.26 及以上、Node 24、Python 3.12、Chrome 和 Docker Desktop。Python 环境需安装 backend/requirements/dev.txt 以及 requests、python-docx 等合成数据依赖。Docker 需预有 [lab.py](lab.py) 中标识的本地 API 测试镜像或在新实验中换成兼容的本地镜像，并预备各中间件镜像。前端按仓库锁文件安装。示例命令为 PowerShell，使用已激活的 Python 虚拟环境。
- 密码、合成 realm、原始输入、响应、断言中间结果和本地测试二进制放在工作树 `tmp/go-reg-lab`。这个目录整体由 Git 忽略，包含秘密，不应整体传递、上传或提交。不要打印 lab.env、realm、JWT 或 Compose 展开配置。单独保存脱敏汇总。
- 已有实验保留原目录和数据。仅创建全新实验时运行 init 一次，它拒绝覆盖既有目录。不要在另一个工作树同时启动同名项目。

## 在保留现场的实验中复测

先读 `lab.py ps` 和 [environment.py](environment.py) 的结果，核对项目、卷、端口、密钥挂载来源、网络、主库、账号及写入模式。确认没有其他会话使用同一实验。跳过初始化、首次建库和种子数据。不得用本分支的脚本重建历史项目。前三阶段和第四阶段的完整同步复现命令保留在对应提交，在仓库内用 `git show f6b8572:scripts/loadtest/README.md` 和 `git show f8601d0:scripts/loadtest/README.md` 阅读。同步专用脚本中的 /submit 在本版本只能用于验证拒绝或回退。

## 第四阶段

在 f8601d0 的独立树中查看当时的同步脚本、复测步骤与 [第四阶段结果](../../docs/architecture/go-resumable-results.md)。该项目和端口保持原样。回退联测仅在第五阶段实验网络加载旧 Linux 二进制，不使用该树的中间件。

### 历史脚本索引

当前 Go API 的 [旧提交入口](../../services/go/internal/uploads/submit.go) 固定返回 409。新任务需先授权再派发，收到 202 后等到登记回执才算成功。旧脚本依赖当时的二进制、数据库和项目名，按下表回看对应版本。单独复制旧脚本到当前实验可能导致误判或误操作。

| 旧实验 | 历史入口 | 当前对应检查 |
| --- | --- | --- |
| 早期分库盘点与回执复查 | [前三阶段](https://github.com/Heresy0/DocPilot/tree/f6b85722e977a8cd739cccfb5bb1537938375ac1/scripts/loadtest) 的 `legacy.py`、`replay.py` | 原件与事件用 `async_inventory.py`，历史版本引用用 `history.py` |
| 同步写入、故障和开关 | 同一提交的 `atomic.py`、`cutover.py`、`downstream.py`、`pressure.py`、`recovery.py`、`switches.py` | 当前事务、恢复与隔离用 `async_checks.py`，同步二进制回退用 `async_rollback.py` |
| 同步性能对照 | 同一提交的 `serial.py`、`mixed.py`、`contrast.py` 和 `batch.py send` | 当前三组测量用 `async_benchmark.py`，早期报告仍可用 [report.py](report.py) 读取 |
| 分片与历史迁移同步基线 | [第四阶段实验说明](https://github.com/Heresy0/DocPilot/blob/f8601d05e0831514159dde7fd35f2bd347d857e2/scripts/loadtest/README.md) | 当前专项见上表，原有报告仅适用于当时版本 |

## 准备与启动

以下第一行只在全新实验运行。若本机已有实验，直接使用既有的配置、卷与合成账号，跳过 init、首次建库和 seed。重新编译前先确认没有其他测试正在使用挂载的二进制。

```powershell
python scripts/loadtest/lab.py init
Push-Location frontend
npm.cmd ci --ignore-scripts --no-audit --no-fund
npm.cmd run build
Pop-Location
Push-Location services/go
go mod verify
go vet ./...
go test ./...
go test ./internal/uploads -run '^$' -bench BenchmarkReceive -benchtime=4x -benchmem
go test -c -o ../../tmp/go-reg-lab/upload-test.exe ./internal/uploads
$env:GOOS='linux'
$env:CGO_ENABLED='0'
go build -o ../../tmp/go-reg-lab/bin/upload ./cmd/api
go build -o ../../tmp/go-reg-lab/bin/relay ./cmd/relay
go build -o ../../tmp/go-reg-lab/bin/import-worker ./cmd/import-worker
go test -c -o ../../tmp/go-reg-lab/relay-test ./internal/relay
go test -c -o ../../tmp/go-reg-lab/unacked-test ./cmd/import-worker
go test -c -o ../../tmp/go-reg-lab/amqp-test ./internal/broker
Copy-Item ../../tmp/go-reg-lab/bin/upload ../../tmp/go-reg-lab/upload
go test -c -o ../../tmp/go-reg-lab/core-test ./cmd/api
go test -c -o ../../tmp/go-reg-lab/storage-test ./internal/storage
Remove-Item Env:GOOS,Env:CGO_ENABLED
Pop-Location
```

在支持竞态检测的 Go 环境运行 `go test -race ./...`。本轮使用本机 Go、缓存和离线依赖。Windows 上本机旧版 MinGW 的默认链接结果无法启动时，使用 `go test -count=1 -p 2 -race '-ldflags=-linkmode=external -s -w' ./...` 在设置 GOOS 前完成检查。首次初始化先迁移 public，再初始化同库 uploads，最后启动同项目的服务。

```powershell
# 回退探针使用第四阶段的独立 Linux 二进制。先在 f8601d0 的工作树用 go build -o <本树>/tmp/go-reg-lab/sync ./cmd/api 构建
python scripts/loadtest/lab.py up -d --no-build --pull never --wait postgres
python scripts/loadtest/lab.py run --rm --no-deps migrate
python scripts/loadtest/lab.py db
python scripts/loadtest/lab.py db-shared
# 只在新实验的独立 PostgreSQL 开启事务提交时间。重启该容器后等就绪
python scripts/loadtest/lab.py exec -T postgres psql -U contracts -c "ALTER SYSTEM SET track_commit_timestamp='on'"
python scripts/loadtest/lab.py restart postgres
python scripts/loadtest/lab.py exec -T postgres psql -U contracts -c "SHOW track_commit_timestamp"
python scripts/loadtest/lab.py up -d --no-build --pull never redis rabbitmq keycloak contract-cache bucket-init contract-milvus contract-model-fixture api outbox-relay document-worker frontend uploads
python scripts/loadtest/lab.py ps
python scripts/loadtest/lab.py seed
python scripts/loadtest/lab.py exec -T document-worker python -m backend.app.contracts initialize-vectors
python scripts/loadtest/lab.py mode paused
python scripts/loadtest/lab.py mode go
python scripts/loadtest/lab.py --profile sync-rollback up -d --no-build --no-deps --pull never uploads-sync
python scripts/loadtest/handover.py
python scripts/loadtest/lab.py --profile sync-rollback stop uploads-sync
python scripts/loadtest/lab.py up -d --no-build --no-deps --pull never upload-worker upload-relay
python scripts/loadtest/environment.py
python scripts/loadtest/relay_handover.py
```

首次启动等待各依赖就绪。bucket-init 正常结束后退出。同步探针仅走实验内部网络。handover 仅供尚无派发记录的新项目，先验同步提交和旧暂存，再切到 async。relay_handover 要求 document_owner=python，暂停文档发布，生成待发样本，只读比对后以 Python → Go → Python → Go 顺序交接。最后 Python Relay 停止，文档 Worker 保持运行。已验收环境直接从下面的串行检查进入，避免重复切换。构建更新时先排空再单独停相应的实验服务。API 和工具的两份二进制需一致。

## 5A 联测

下列脚本会在此专用隔离域改变测试授权、触发可恢复的错误、停启指定服务、终止合成任务执行进程、验证符合条件的暂存文件回收。运行前检查端口和项目名，不允许在业务环境使用。每次生成唯一命名的原始记录。单独选用探针时把名字追加到 async_checks.py 命令后，例如 `async_checks.py async_auth async_history_fence`。

```powershell
python scripts/loadtest/async_analysis_test.py
python scripts/loadtest/async_checks.py
python scripts/loadtest/async_rollback.py
```

- [async_transactions.py](async_transactions.py) 的 pressure 用例在合成批量的第 3 次失败后暂停批量消费。让第 4 次消息先发至 RabbitMQ，再暂停文档投递，以一份真实任务占满临时设为 1 的文档额度。验证普通批量不被领取、死信正常投递。最后恢复原阈值和开关，明确重新授权、重放并核对三项结果。仅在无其他文档待办的独立实验中运行。
- [async_checks.py](async_checks.py) 先核对模式和开关，串行检查网关公开字段、真实登录、单份 PDF/DOCX/扫描件、原件下载和权限链，历史顺序、跳号冲突、两次事务、丢响应、双队列、发布异常、消费者退出和死信。[async_boundaries.py](async_boundaries.py) 在五种登记写入后逐一强制回滚。每次通过非事务序列确认两路确实触发，并对照合同最新版本号、原件候选和业务表。另有 [async_storage.py](async_storage.py) 重放暂存丢失、替换、正式对象不符、本地损坏和恢复，minio 复跑实际 SDK、请求校验和最小访问权限。包含 Python 原投递用例及独占小队列触发的真实否定确认。身份探针临时将隔离 realm 的令牌寿命调至 5 秒，每次签发后立即还原并检查，仅测试中的服务角色会短暂失去验证函数执行权。提交故障探针只在隔离 Worker 的单连接测试池对登记事务丢弃成功响应，保留原主库结果。检查各自日志，失败时先恢复开关并核对在途派发。
- Chrome 只访问隔离回环地址。使用系统 Chrome 或指定 CHROME_BIN。脚本覆盖分片中断和刷新、修正行、清单导出、关闭浏览器后重新登录。不复用系统浏览器配置。合成委托只针对当前行，关闭页面不等同撤销。
- [async_rollback.py](async_rollback.py) 关闭准入，取消未决测试行，切回同步二进制，重投旧消息，核对权限、存量回执、原件及新操作，再恢复异步。它需要预先创建并停止的 uploads-sync。不得替换为线上接口。

## 5B 统一事件表联测

从已保存的 5A 现场继续时，先排空并核对两个旧表。执行 `python scripts/loadtest/lab.py db-shared`，装入本阶段的二进制并重启实验中的 API、Worker 和 Go Relay。首次建立新实验已在启动步骤安装 008。重复执行只更新对象定义和权限，原有数据与写入选择器保持不变。不要重建实验项目。先在旧表模式运行 `single.py`、`async_transactions.py` 和 `async_rollback.py`。确认文档发布权为 go，两个选择器均为 legacy，所有通道开启且业务队列已排空。

```powershell
python scripts/loadtest/shared_handoff.py
python scripts/loadtest/shared_documents.py
python scripts/loadtest/shared_drill.py
python scripts/loadtest/async_checks.py --shared
python scripts/loadtest/stream_slots.py
python scripts/loadtest/async_hundred.py $sample --shared
```

- [shared_drill.py](shared_drill.py) 在空闲的 shared 实验库内运行恢复演练实际使用的积压查询和释放 SQL。合成两个合同、六个未发事件，核对仅指定合同的两条允许释放的事件变为到期，保留租约、隔离和无关事件。整笔事务回滚，不启动另一个项目。
- [shared_handoff.py](shared_handoff.py) 要求初始状态为两张旧表。它按导入、文档顺序切换和分别回退，在每次切换前保留两边的到期、延迟、未写回确认和已发样本，模拟文档写入方持锁并回滚，核验 Python 待发检查、恢复扫描、积压指标、ID、投递时间及业务结果。两条故意构造的未知消息应一直隔离，不能把它们记为正常排空。末态为两类 shared。
- [shared_documents.py](shared_documents.py) 只在业务队列为空时暂停文档消费者。用同一实验的临时进程接收五个指定任务，分别触发阶段交接、暂时失败、永久失败、租约过期和错误队列重新路由。经 HTTP 验证暂停、重试和重复重试后恢复消费。OCR 复核另由 single、history 和百行回归覆盖。两类已切到 shared 的现场可从此项开始。
- [stream_slots.py](stream_slots.py) 使用同一实验内的临时 Go API 进程，独立名称、无宿主端口，分别配置每类 1 路和 2 路。先占满批量，再保持单份传输，对两类超额请求检查 429 与 Retry-After。按提示退避后再传，原应用实例检查所有会话的暂存结果，并确认零登记。此测试不测多副本容量，性能三组仍为一个服务实例。
- `lab.py destination import paused` 和 `lab.py destination import legacy` 可依次切回旧导入表，文档单独指定 `document`。正式操作前按[切换与撤回](../../services/go/README.md#切换与撤回)核对在途事务和租约。旧表排空后保留适配器。同步回退探针要求两个选择器都已回到 legacy。
- 如需精确复现切换前的版本，使用 `7de7ff2` 的文档和程序。本分支的 `async_checks.py` 无标志时要求 008 已安装且两个选择器仍为 legacy。百行程序也须与当前写入选择器一致，传 `--shared` 才查新表。

## 百份清单与交互性能

`$sample` 仅指向上一轮已确认的合成百份目录，包含校验过的 case-*、baseline-* 文件和清单。仅复用公开合成内容。新实验自动生成库、密钥、批次和目标。性能组连续运行时禁止交叉注入故障、清理或重启。测量前单独确认主库已开启 track_commit_timestamp。每组将两个写入选择器、通道和批量上限记录在 config.json，三组配置不一致时汇总会拒绝对比。

```powershell
# 在 legacy 选择器下使用下一行，shared 已在上节跑过百行
python scripts/loadtest/async_hundred.py $sample
python scripts/loadtest/async_benchmark.py ordinary $sample
python scripts/loadtest/async_benchmark.py mixed $sample
python scripts/loadtest/async_benchmark.py backlog $sample
python scripts/loadtest/async_ledger.py $mixedDirectory $backlogDirectory
python scripts/loadtest/async_report.py $ordinaryDirectory $mixedDirectory $backlogDirectory
```

- 百份使用原计数口径，分别核验 100 行、95 份登记或复用、5 条无效、90 个初始文档事件及 5 次复核。修正样本单列。
- 每组固定预热两次，随后 3 个 100 秒窗口，每 5 秒依次执行列表、全文、比较及 1 次独立上传。新增和复用交替，各 30 次。混合组每轮同时上传 100 份新增合同，等待清空后开始下一轮。积压组先停批量投递和消费，依次提交 10 批，确证主库 1000 项已排队、零受理后同时恢复。窗口后继续跟踪直至全部发布。不得把派发持久化记为已登记。
- 要复现 5B 性能组，先核实 `dp-async-f6b8572` 实验里两个选择器都为 shared、所有开关开启、没有等待的文档和派发。在隔离库记录 `uploads.flow`，仅在这三组期间把 `document_backlog_limit` 从 12 调到 2，完成排空与核对后还原。5A 性能、故障与百行回归用原值 12。性能汇总只在预定 5 秒间隔、至少三轮每轮二十次、无失败、全部新增就绪且千份初始受理为零的情况下判定目标。缩短时间的冒烟检查另记。
- 报告中的 `before_queue` 从客户端发起计到数据库排队时间戳，含退避。时钟异常且不能拆分的样本仍计入总耗时。`cpu_mean_by_service` 为各容器窗口内 CPU 样本均值，`db_rollbacks_per_s` 从首末样本的全库事务计数估算，含空轮询与窗口间隔，不能用来统计业务失败。
- 真实延迟按操作键校对。每个单份操作前后各向主库取 5 个时钟样本，采用往返最短的样本校正客户端起点。登记终点为已受理派发表行的提交时间，新增就绪时间取成功任务最后提交。客户端记录每次尝试、429 等待和错误。报告按操作统计失败，百分位按最近秩，分别列入样本数。若时钟跳变或出现负耗时，校准按排队、领取、提交的因果顺序以及 HTTP 起止约束筛选可能的偏移分段，取最晚可行提交。同时保留从首次上传到最后一次派发前和查询确认的上下界。无法求解时采用单调时间上界并留空无法分解的字段。文件夹还保存实时系统统计、排队确认、每个窗口结束时的积压及逐项对账。输出文件均在实验目录，请勿整包分享。

## 既有离线题集

另开新目录保存原题集与测量。以下命令只用本地依赖，评分规则见[原质量报告](../../docs/evaluation/quality.md)。

```powershell
$evalRoot='tmp/go-reg-lab/existing-eval-'+[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
New-Item -ItemType Directory -Path "$evalRoot/fields" | Out-Null
python -m scripts.evaluation.fields_eval --output "$evalRoot/fields/result.json"
python -m scripts.evaluation.benchmark run --output "$evalRoot/payment"
python -m scripts.evaluation.payment_holdout run --output "$evalRoot/payment-extra"
```

## 结束与复核

```powershell
python scripts/loadtest/lab.py run --rm --no-deps cleanup
# 汇总投递、候选、Go 和 Python 两条盘点，要求工作队列已空
python scripts/loadtest/async_inventory.py
# 也可分别按以下方式只读复查
python scripts/loadtest/lab.py run --rm --no-deps reconcile
python scripts/loadtest/lab.py exec -T api python -m backend.app.contracts originals --mode check
python scripts/loadtest/lab.py stop
```

若系统时钟回拨，确认时间可能早于可投递时间。逐项对账和盘点均保留严格时间断言，在输出业务核对和双副本证据后报告失败。按事件 ID 比对主库提交、原始投递日志、任务与代次，单独记录时钟异常。不得修订主库时间戳来消除历史失败。

清理按每次最多 500 个会话执行，按需重复预览与应用。盘点只读，故障注入产生的未引用候选和隔离项需与已登记版本分开统计。停止仅针对指定实验，保留卷、镜像和原始结果。不要执行 down -v 或全局清理。
