# 上传隔离验收

在本工作树根目录运行。所有命令仅适用于本机合成数据。参考[服务与切换说明](../../services/go/README.md)、[接口](../../api-contracts/uploads.md)、[前三阶段基线](../../docs/architecture/go-upload-results.md)和[第四阶段结果](../../docs/architecture/go-resumable-results.md)。不要用仓库根目录的默认 Compose 或正式服务验证。

## 环境边界

[lab.py](lab.py) 固定使用本机 Docker Desktop 的 desktop-linux 上下文、项目 `dp-resume-f6b8572`、工作树的 `tmp/go-reg-lab/lab.env`、显式的四个 Compose 文件和 local-oidc、local-redis、hybrid-fixture 三个 profile。上传覆盖文件是 [compose.upload-lab.yaml](../../deploy/compose/compose.upload-lab.yaml)。只有前端和 Keycloak 映射到回环端口 30842、30843。Go、Python、数据库、合同 MinIO、RabbitMQ、Redis、Milvus、etcd、向量存储 MinIO 和模型替身位于内部网络。原有文档 Worker 在隔离环境套用 [profile_documents.py](profile_documents.py) 记录向量调用与 Milvus 的耗时、调用数、字节数，不产生新的服务。

- 先确认独立项目名、卷、网络与端口没有被别的工作树占用。脚本会启停这个项目的单个服务，注入数据库触发器、修改合成账号权限和生成损坏测试对象。不得指向共享数据库、真实身份或已有业务卷。请串行执行各组。
- 本机使用 Go 1.26 及以上、Node 24、Python 3.12、Chrome 和 Docker Desktop。Python 环境需安装 backend/requirements/dev.txt 以及 requests、python-docx 等合成数据依赖。Docker 需预有 [lab.py](lab.py) 中标识的本地 API 测试镜像或在新实验中换成兼容的本地镜像，并预备各中间件镜像。前端按仓库锁文件安装。示例命令为 PowerShell，使用已激活的 Python 虚拟环境。
- 密码、合成 realm、原始输入、响应、断言中间结果和本地测试二进制放在工作树 `tmp/go-reg-lab`。这个目录整体由 Git 忽略，包含秘密，不应整体传递、上传或提交。不要打印 lab.env、realm、JWT 或 Compose 展开配置。单独保存脱敏汇总。
- 已有实验保留原目录和数据。仅创建全新实验时运行 init 一次，它拒绝覆盖既有目录。不要在另一个工作树同时启动同名项目。

## 在保留现场的实验中复测

先用 `lab.py ps` 与 [environment.py](environment.py) 核对服务、映射、数据库、镜像和网络，确认合成账号及原件卷归属。下列两条 1/1 历史对照示例要求现有上传容器已在 1 路上传、1 路登记、完整回读的配置下运行。第四阶段新项目默认 2/1，按下文专节执行。合同写入模式为 go。与实际配置不符时停止，不替换容器。不要执行后文首次初始化、重建、故障清理或应用清理的命令。

```powershell
python scripts/loadtest/lab.py ps
python scripts/loadtest/environment.py
python scripts/loadtest/lab.py exec -T uploads printenv UPLOAD_STREAMS UPLOAD_COMMITS UPLOAD_NATIVE_SHA256
python scripts/loadtest/test_mixed.py
$sample='hundred-<保留的原始百份目录时间戳>'
python scripts/loadtest/contrast.py $sample 1/1 --mixed --keep-service
python scripts/loadtest/contrast.py $sample 1/1 --mixed --keep-service --interval-ms 1200
python scripts/loadtest/permissions.py
python scripts/loadtest/auth_outage.py --keep-service
$env:CHROME_BIN='C:/Program Files/Google/Chrome/Application/chrome.exe'
$env:LAB_UPLOAD_LIBRARY_ID=python -c 'import sys;sys.path.insert(0,"scripts/loadtest");from lab import fresh_library; print(fresh_library())'
node frontend/tests/upload-lab.mjs
node frontend/tests/upload-lab.mjs --lost
node frontend/tests/upload-lab.mjs --batch --lost --repair
docker --context desktop-linux image inspect --format '{{.Id}}' caddy:2-alpine
python scripts/loadtest/lab.py run --no-deps -T reconcile
python scripts/loadtest/lab.py exec -T api python -m backend.app.contracts originals --mode check
```

按顺序逐项确认成功，遇错保留本轮输出。旧入口的浏览器验收须先排空在途操作，再按 `go → paused → legacy` 切换，用同一浏览器脚本加 `--legacy`，完成后经 paused 恢复 go。盘点安排在所有写入验收之后，仅读取并报告差异，保留一次性盘点容器。可用 `lab.py stop` 只停止这个实验的常驻服务。权限测试仅对本地合成租户使用短时令牌、授权变更和测试触发器，结束后恢复。auth_outage 的 `--keep-service` 跳过需替换上传容器的 JWKS 地址故障，这项以 null 标注。它另用本地 Go 缓存离线构建[鉴权联测](../../services/go/internal/platform/identity_lab_test.go)，通过标准输入传递合成令牌、预期主体和隔离 Keycloak 公钥。仅在回环测试服务器模拟首次 JWKS 503，验证冷启动拒绝与恢复，不改正在运行的 API。该项单独记录为 middleware_jwks_503_then_recovery。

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
Copy-Item ../../tmp/go-reg-lab/bin/upload ../../tmp/go-reg-lab/upload
go test -c -o ../../tmp/go-reg-lab/core-test ./cmd/api
go test -c -o ../../tmp/go-reg-lab/storage-test ./internal/storage
Remove-Item Env:GOOS,Env:CGO_ENABLED
Pop-Location
```

在支持竞态检测的 Go 环境运行 `go test -race ./...`。本次 Linux 竞态验证使用离线 vendor 目录，未把依赖源代码加入仓库。Windows 上本机旧版 MinGW 的默认链接结果无法启动时，使用 `go test -count=1 -p 2 -race '-ldflags=-linkmode=external -s -w' ./...` 在设置 GOOS 前完成检查。首次初始化先迁移 public，再初始化同库 uploads，最后启动同项目的服务。

```powershell
python scripts/loadtest/lab.py up -d --no-build --pull never --wait postgres
python scripts/loadtest/lab.py run --rm --no-deps migrate
python scripts/loadtest/lab.py db
python scripts/loadtest/lab.py up -d --no-build --pull never redis rabbitmq keycloak contract-cache bucket-init contract-milvus contract-model-fixture api outbox-relay document-worker frontend uploads
python scripts/loadtest/lab.py ps
python scripts/loadtest/lab.py seed
python scripts/loadtest/lab.py exec -T document-worker python -m backend.app.contracts initialize-vectors
python scripts/loadtest/environment.py
```

[环境核对脚本](environment.py)只在服务就绪后执行。它仅读取实验项目的服务标识、镜像、CPU 和内存上限、网络、卷名、映射端口、数据库版本和构建摘要，禁止将未经筛选的 Docker 详情写入报告。

首次启动需等待 PostgreSQL、Keycloak、对象存储、向量库和 API 就绪。bucket-init 完成后退出。若已有实验只启动上表中的服务，保留现有模式并查询状态。若只重载 Go，先排空写入并用 `lab.py stop uploads`，构建二进制并同步以上两份副本，再 `lab.py start uploads`。API 挂载 bin 目录，工具挂载 upload 文件。不得覆盖运行中的文件。

## 验收顺序

先在 legacy 模式记录旧入口单份基线，再暂停、排空并切换 Go。后续 `mode` 命令由 [switch.sql](../../services/go/switch.sql) 在主库检查互斥和未决状态。遇到失败先核对主库，禁止强行更改写入方。

```powershell
python scripts/loadtest/probe.py baseline
python scripts/loadtest/lab.py mode paused
python scripts/loadtest/lab.py mode go
python scripts/loadtest/probe.py stage1
python scripts/loadtest/lab.py exec -T uploads cat /sys/fs/cgroup/memory.peak
python scripts/loadtest/stage_check.py
python scripts/loadtest/limits.py
python scripts/loadtest/lab.py run --rm --no-deps -T storage-probe
$binary=(Resolve-Path 'tmp/go-reg-lab/storage-test').Path.Replace('\','/')
python scripts/loadtest/lab.py run --rm --no-deps -T -v "${binary}:/storage-test:ro" -e DOC_PILOT_MINIO_LAB=1 --entrypoint /storage-test storage-probe '-test.run' '^TestIsolatedMinIO$' '-test.v'
```

`stage_check.py` 仅把刚刚生成的四个会话改为过期，检查历史版本、删除标记及未完成分片。清理命令还会按规则回收同一实验内其他符合条件的暂存对象。SDK 探针仅在独立的 test 前缀中验证复制、条件写入、错误摘要、分段上传和丢响应。

第二阶段下列脚本分别验证上传、原子性、授权、依赖故障、存储回退、空间与并发、恢复、入口互斥和下游协议。取证完成再运行清理，验证重放不依赖暂存。cutover 完成后停留在 legacy，便于进行旧路径浏览器试验。随后经 paused 恢复 go，再运行清理后重放。

```powershell
python scripts/loadtest/single.py
python scripts/loadtest/atomic.py
python scripts/loadtest/permissions.py
python scripts/loadtest/auth_outage.py
python scripts/loadtest/originals.py
python scripts/loadtest/pressure.py
python scripts/loadtest/recovery.py
python scripts/loadtest/switches.py
python scripts/loadtest/cutover.py
$env:CHROME_BIN='C:/Program Files/Google/Chrome/Application/chrome.exe'
node frontend/tests/upload-lab.mjs --legacy
python scripts/loadtest/lab.py mode paused
python scripts/loadtest/lab.py mode go
python scripts/loadtest/broker_test.py
python scripts/loadtest/lab.py run --rm --no-deps cleanup
python scripts/loadtest/lab.py run --rm --no-deps cleanup --apply
python scripts/loadtest/replay.py
python scripts/loadtest/serial.py
```

第三阶段先另起一库打通两份文件，再准备独立的百份清单。将 prepare 打印的文件夹名传给后续命令。send 自带确认、复核前后的核对、下载与重放。check 读取现有结果并验证原文、比较和撤权，events 按首次修订保存的 ID 回查初始事件、历史事件和复核事件，fix 单独处理 R096 且仅对未修正的批次执行一次。保留修正前的所有记录。

```powershell
python scripts/loadtest/batch.py demo
python scripts/loadtest/batch.py prepare
$sample='hundred-<刚生成的时间戳>'
python scripts/loadtest/batch.py send $sample
python scripts/loadtest/audit.py check $sample
python scripts/loadtest/audit.py events $sample
python scripts/loadtest/audit.py fix $sample
python scripts/loadtest/core.py
python scripts/loadtest/quota.py
python scripts/loadtest/batch_faults.py
python scripts/loadtest/downstream.py
```

`core.py` 通过标准输入向临时测试进程传递本次身份，直接调用 Executor，用真实受限账号复查单份、批量、权限撤销、旧修订、同键重放和原任务关联。quota.py 使用大文件的声明大小测试预留，不实际生成 GiB 文件。它验证在同一清单上并发修正，以及预检、确认时的总预算。仅对本次新建实验库里分配的待传会话加速过期，再运行标准清理。downstream 只中断隔离的现有 RabbitMQ、文档 Relay 和本地模型替身，覆盖确认后进程退出、重投、解析与索引失败以及乱序发布。不创建任何导入队列。

```powershell
$env:CHROME_BIN='C:/Program Files/Google/Chrome/Application/chrome.exe'
node frontend/tests/upload-lab.mjs
node frontend/tests/upload-lab.mjs --lost
node frontend/tests/upload-lab.mjs --batch --lost --repair
python scripts/loadtest/contrast.py $sample 1/1 2/1 2/2
python scripts/loadtest/contrast.py $sample 1/1 2/1 2/2 --mixed
# 交互 P95 超标时单独验证限速，示例将批次行的发起间隔设为至少 1200 毫秒
python scripts/loadtest/contrast.py $sample 1/1 --mixed --interval-ms 1200
python scripts/loadtest/report.py $sample 'trial-<选择一组>' 'mixed-<选择一组>'
# 仅合并数据、计时方式、并发和间隔均相同的完整混跑，按原始操作重算百分位
python scripts/loadtest/report.py --pool-mixed 'mixed-<第一轮>' 'mixed-<第二轮>' 'mixed-<第三轮>'
# 仅对已完成 check、events 和 fix 的百份验收目录核对并输出脱敏行表
python scripts/loadtest/report.py --rows $sample
```

浏览器显式限制为实验的两个回环地址。新旧端点演练通过 `--legacy` 选择旧流程。对照使用同一文件字节和顺序，逐组新建独立库并预置 37 版。混跑另设一库，直接复用同一件已就绪原件，不污染批量的数据库增量。日常负载每 5 秒发起列表、搜索、比较及单份上传各一次，每种接口各 20 个观测，包含两轮预热之外的固定测量周期。预热另计。逐次记录请求耗时、状态和实际等待。与浏览器一致，仅文件传输和登记遇到明确 429 时按原操作等待 2 秒、4 秒，各最多再试两次。其他请求的 429 直接计入失败，超时单列。按需重新运行以上对照命令，保留每次独立目录。限速仅调整压测客户端，不改变服务配置或用户数据。report.py 只读，按最近秩法给出百分位。有效吞吐从本轮首次请求开始到最后一项返回计，重试耗时算在原请求内。phases 分解按原操作、阶段和尝试次序归组，attempt_seconds 包括所有尝试，success_seconds 只统计最终成功操作并含等待。批次登记的 5 项 422 作为预期输入拒绝单列，不能算作系统故障。旧记录缺少尝试计时时不补造明细。保持容器时，内存峰值、网络和磁盘计数可能跨多轮累积。

## 第四阶段

仅在独立项目运行。确保写入模式 go，保留 Python Relay 和文档 Worker。先核实公开配置、原生分片行为，再串行执行网络中断、存储与进程故障、权限、历史迁移、百份回归及浏览器。parts_recovery 会在新会话合并时强制中止本项目上传进程并重新启动。permissions 会临时改变本实验用户的权限。历史脚本各建一库，互不覆盖。

```powershell
python scripts/loadtest/gateway.py
$binary=(Resolve-Path 'tmp/go-reg-lab/storage-test').Path.Replace('\','/')
python scripts/loadtest/lab.py run --no-deps -T -v "${binary}:/storage-test:ro" -e DOC_PILOT_MINIO_LAB=1 --entrypoint /storage-test storage-probe '-test.run' '^TestNativePartsLab$' '-test.v'
python scripts/loadtest/resumable.py
python scripts/loadtest/parts_recovery.py
python scripts/loadtest/history.py
python scripts/loadtest/history_retry.py
python scripts/loadtest/permissions.py
python scripts/loadtest/broker_test.py
# 用上文第三阶段 prepare、send、check、events、fix 和 report --rows 生成独立样本
$env:CHROME_BIN='C:/Program Files/Google/Chrome/Application/chrome.exe'
$env:LAB_UPLOAD_LIBRARY_ID=python -c 'import sys;sys.path.insert(0,"scripts/loadtest");from lab import fresh_library; print(fresh_library())'
node frontend/tests/upload-lab.mjs --resume --refresh --lost
node frontend/tests/upload-lab.mjs --lost
node frontend/tests/upload-lab.mjs --batch --controls --lost --repair
python scripts/loadtest/contrast.py $sample 2/1 --mixed --keep-service
python scripts/loadtest/report.py 'mixed-2-1-<本轮时间戳>'
# 以下为独立实验限定的清理应用。先确认预览和该轮两个样本的文件名
python scripts/loadtest/parts_cleanup.py 'resume-expired-<时间戳>.json' 'resume-large-<时间戳>.json'
python scripts/loadtest/parts_cleanup.py 'resume-expired-<时间戳>.json' 'resume-large-<时间戳>.json' --apply
python scripts/loadtest/lab.py run --no-deps -T reconcile
python scripts/loadtest/lab.py exec -T api python -m backend.app.contracts originals --mode check
```

parts_cleanup 先确认失效样本的分片仍在，应用时会处理本实验满足条件的会话（最多 500 个），再重放另一条成功操作，不修改正式原件。清理器与故障脚本不可在已保留的往轮数据上运行。只读盘点放到最后。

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
python scripts/loadtest/lab.py run --rm --no-deps cleanup --apply
python scripts/loadtest/lab.py run --rm --no-deps reconcile
python scripts/loadtest/lab.py exec -T api python -m backend.app.contracts originals --mode check
python scripts/loadtest/lab.py stop
```

清理按每次最多 500 个会话执行，按需重复预览与应用。盘点只读，故障注入产生的未引用候选和隔离项需与已登记版本分开统计。停止仅针对指定实验，保留卷、镜像和原始结果。不要执行 down -v 或全局清理。历史分库检查脚本 legacy.py 仅针对上次已停用的合成实验，常规验收无需运行。
