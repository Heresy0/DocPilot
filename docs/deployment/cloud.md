# DocPilot 单机云部署与发布

> v0.2.0 首次跨配置变更按[升级与回退](upgrade-020.md)执行。下文旧版安装步骤仅用于历史核对。

适用范围为一台独立 Linux amd64 主机。云端项目固定为 `docpilot-prod`。首次安装从空环境开始，使用新的身份域、数据库、队列和卷。迁移已有用户、合同或向量需要单独制定并批准迁移清单。不要把本机 8012、Alice 的身份绑定或 SOPilot 东京项目作为安装输入。

[生产覆盖文件](../../deploy/cloud/compose.yaml) · [发布工作流](../../.github/workflows/docpilot-release.yml) · [主机命令](../../deploy/cloud/ops.py) · [回退逻辑](../../deploy/cloud/release.py) · [备份逻辑](../../deploy/cloud/backup.py)

## 发布前决定

1. 确认云账号、主机标识、CPU 架构、SSH 主机公钥指纹、IP、安全组和入口模式。隧道模式核对客户端和服务器的回环端口 18112。双域名 HTTPS 模式还要确认业务域名、登录域名、DNS 和 80/443。两种模式都要核对服务器的回环端口 8312。发现已有项目或端口冲突就停止安装。
2. 确认要发的提交、两个 GHCR 包、镜像摘要、数据范围、迁移兼容性、允许停写时间、恢复点和回退负责人。记录审批人及预期维护窗口。
3. 核实百炼北京业务空间、模型访问权限、数据外发范围和费用上限。首发先用合成合同验收。真实合同接入前确认向量和重排允许发送的文本范围。Qwen 主题解析和辅助选句分别要求当次授权。
4. 确认专用加密备份仓库和密钥托管位置。首发演练可使用本机仓库，接入真实合同前评估异机副本。完整冷备需要临时磁盘和维护窗口，备份期间应用会短暂停止服务。先在同规格隔离主机测量时间和磁盘余量。

## CI、版本和审批

| 事件 | 结果 |
| --- | --- |
| PR、main 和匹配的开发分支 | [现有 CI](../../.github/workflows/contracts-ci.yml)继续执行后端、前端、真实 PostgreSQL、RabbitMQ、Milvus 冒烟，新增云端配置、故障注入和隔离恢复演练。无生产密钥 |
| 向受保护的 `release/docpilot` 发布分支推送 | 在该提交上复用完整 CI。成功后构建并发布 `ghcr.io/heresy0/docpilot-api` 和 `ghcr.io/heresy0/docpilot-frontend`。仅构建作业有包写权限 |
| 验证候选 | 用只读令牌读取两个清单，将版本、提交、两个 SHA256 和主机配置摘要写入 Actions 摘要。只把这对摘要用于部署 |
| 人工审批 | `production-docpilot` 保护部署作业。再次核对审批规则、分支最新提交、固定 SSH 主机密钥和目标地址。通过后由主机固定命令执行。并发发布串行，主机锁也覆盖备份和回退 |
| 发布完成 | 主机 `/var/lib/docpilot/active.json` 标识当前和上一版。`releases/` 保存历史记录。每次切换记录实际 SQL 版本、备份 ID 和时间 |

[VERSION](../../deploy/cloud/VERSION) 使用 `vMAJOR.MINOR.PATCH`。初始值是候选版本号，不代表已经上线。正式版本在发布 PR 内更新。镜像标签为 `sha-<完整提交>` 及 `<版本>-<前12位提交>`。重跑构建可能生成不同摘要，必须复核新的候选。至少保留当前和上一组摘要、本机镜像、配置与对应源码。

### GitHub 端设置

- 用 PR 保护 `release/docpilot`，审核 workflow、Dockerfile、迁移和部署目录的变更。禁止强推。保持 `release/tokyo` 及 `production-tokyo` 原样。
- 新建 [GitHub Environment](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments) `production-docpilot`，添加指定审核人，关闭管理员绕过。仅允许一条自定义分支规则 `release/docpilot`，类型为 branch。多人值守时启用禁止自审。缺少保护规则、错误分支、API 不可用时，[检查脚本](../../deploy/cloud/check-approval.sh)拒绝部署。
- SSH 使用 22 端口。隧道模式下 `DOCPILOT_SSH_HOST` 和 `DOCPILOT_APP_HOST` 都填写获批服务器的同一个 IPv4 地址，不能填回环地址。HTTPS 模式下前者为 SSH 主机名或 IPv4 地址，后者为不含协议的业务域名。环境机密 `DOCPILOT_SSH_PRIVATE_KEY` 和 `DOCPILOT_SSH_KNOWN_HOSTS` 分别为受限发布账号的专用私钥和离线核验过的主机公钥条目。不要在发布时临时信任网络返回的密钥，也不要上传管理员的私钥。
- GHCR 两个包建议设为私有，授予当前仓库 Actions 构建和读取权限。确认组织策略允许工作流发布包。[只读部署令牌](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)经 SSH 标准输入传到主机。Docker 登录目录只临时保留在 `/run`。
- 环境审批与发布范围确认都完成后再发布。开发分支没有生产发布入口。若仓库改名、转私有或更换 owner，要重新验证仓库限制、包名及审批规则 API 的读取权限。

### 第三方镜像同步

云主机只拉取 `ghcr.io/heresy0/docpilot-mirror-*` 下锁定的 Linux amd64 清单。11 个基础镜像由 15 个服务复用，应用镜像仍走独立的发布与审批流程。公开 CI 和隔离演练使用锁定的 Docker Hub、Quay 上游源，无需生产凭据。

[镜像清单](../../deploy/cloud/mirrors.json)记录上游版本与索引摘要、amd64 子清单摘要和配置摘要。只在 [独立工作流](../../.github/workflows/docpilot-mirrors.yml) 的专用分支 `codex/ghcr-docpilot-mirrors` 推送受审核的镜像清单、工具或工作流变更，才会触发同步。工作流只使用该作业的 `packages: write` 权限，逐项核对平台和内容，在 GHCR 添加带版本和子清单摘要前缀的标签，拒绝覆盖不同内容。工作流无 SSH 步骤，不发布应用。

变更上游版本时先复核来源、许可及 linux/amd64 清单，更新锁文件，等待独立工作流验证通过。将同一份锁文件和工具纳入受审核的部署分支，重新核对主机配置指纹。已经运行的主机需要单独的中间件维护计划。保留回退窗口内用过的所有摘要。

[镜像命令](../../deploy/cloud/mirrors.py)默认不会自动拉取。可在可信工作站使用 Docker Buildx 复核来源及目标。只读账号无需上传权限。

~~~sh
python3 -B deploy/cloud/mirrors.py list
python3 -B deploy/cloud/mirrors.py verify-source
python3 -B deploy/cloud/mirrors.py verify
~~~

在确认的目标机上，`python3 -B deploy/cloud/mirrors.py pull` 只拉取和核对这 11 个基础镜像，不创建容器、卷或网络。可追加 `--only milvus` 限定一个镜像。用 `verify-local` 离线复查平台、仓库摘要和镜像 ID。不同 Docker 存储后端可能以配置或平台清单摘要标识镜像，两种情况都必须命中准确的仓库摘要。

本项目的公开上游镜像可由 GHCR 匿名拉取。首次安装在临时只读登录有效期内按摘要拉取应用与基础镜像，随后清除登录目录。恢复未完成的首次安装前，先核实所有本地镜像完整。日常 CD 仅拉取两个应用镜像。正式发布前分别确认 API 和前端包的可见性及工作流读取权限，避免将业务镜像沿用公开依赖的可见性。

## 主机准备

建议 Python 3.12、Docker Engine 28 或更新版本、带 [!reset 和 !override](https://docs.docker.com/reference/compose-file/merge/) 的 Compose v2.31 或更新版本、systemd、Restic 0.16.4 或更新版本、curl、OpenSSH 和 sudo。需要 SSD、时钟同步和 Milvus 支持的 CPU 指令集。SSH 限制管理来源并确认审批作业可达。隧道模式不开放任何公网 Web 端口。只有采用双域名 HTTPS 时才放行 80/443。不要将 Docker socket 暴露给外部或交给部署账号。

安装物取自审核过的提交。下例在可信检出目录生成配置包，`REVISION` 是审批清单中的完整 SHA。核对归档摘要再交给主机管理员。归档和私有文件保存在仓库之外。

~~~sh
git archive --format=tar --output=/tmp/docpilot-host.tar "$REVISION" \
  deploy/cloud deploy/compose deploy/keycloak deploy/monitoring deploy/docker/originals-policy.json
sha256sum /tmp/docpilot-host.tar
~~~

以下命令仅在已确认的全新云主机上由 root 执行。不能覆盖已运行的安装目录。固定命令不接受远端路径、Compose 内容或脚本。

~~~sh
set -eu
umask 077
mkdir -m 0755 /opt/docpilot
tar --no-same-owner -xf /tmp/docpilot-host.tar -C /opt/docpilot
cd /opt/docpilot
chmod -R u=rwX,go=rX deploy
chmod 0755 deploy/cloud/receive.sh
~~~

只选择下列一种入口。两个准备命令都拒绝覆盖现有目录，在 `/etc/docpilot` 生成独立凭据、受限的 Redis 配置、Milvus 读写凭据、原件密钥、缓存密钥、Grafana 密码和无用户的 Keycloak realm。`/var/lib/docpilot` 保存维护标记、发布记录和资源样本。两个目录均由 root 持有，权限 0700。部分文件为 0444，供不同非 root 容器以独立只读挂载读取，不要放宽父目录权限。原件 MinIO 与向量 MinIO 互相隔离。正式安装时，PostgreSQL 以不同普通用户分别拥有 `contracts` 与 `identity`。

准备阶段不会启动容器或创建数据库。保持维护标记，暂不创建 `/etc/docpilot/enabled`。主机必须有独立的 `/etc/docpilot/ingress` 文件，缺失或内容错误时拒绝执行 Compose。切换模式涉及 Keycloak 已导入的客户端、回调地址、issuer、代理和审批目标，需单独安排变更。不要重跑准备命令或只改标记。

### 仅用 SSH 隧道

管理员把已核对的云主机 IPv4 传给准备命令。下例中的 `SSH_HOST` 是远端实际地址。

~~~sh
python3 -EsB deploy/cloud/ops.py prepare-tunnel "$SSH_HOST"
~~~

[隧道覆盖文件](../../deploy/cloud/compose.ssh.yaml)只将 [Caddy](../../deploy/cloud/Caddyfile.ssh) 映射至服务器 `127.0.0.1:18112`。Grafana 单独绑定 `127.0.0.1:8312`。业务和登录共用同一个来源，Keycloak 只代理业务域和静态资源。Caddy 检查 Host 并覆盖代理请求头。浏览器回环使用 HTTP，两台主机之间由 SSH 加密。此模式适合可信单机，服务器本地进程也能访问回环入口，用户仍须登录。

获批上线后，在客户端检出目录运行 [隧道脚本](../../deploy/cloud/tunnel.sh)。使用已核验主机公钥、允许本地转发且无其他端口转发规则的 SSH 别名。发布账号禁止转发，不能用于这个步骤。

~~~sh
bash deploy/cloud/tunnel.sh "$SSH_ALIAS"
~~~

保持终端运行，访问 `http://127.0.0.1:18112/`。不要改用 localhost 或 8012，登录回调只接受精确地址。按 Ctrl+C 关闭隧道。建立隧道只表示 SSH 连接成功，发布前没有页面可访问。

### 双域名 HTTPS

如需对外服务，在全新环境使用 `python3 -EsB deploy/cloud/ops.py prepare app.example.com auth.example.com`，把两个示例域名换成获批域名。[HTTPS 覆盖文件](../../deploy/cloud/compose.https.yaml)启用公开入口。两种入口使用下文相同的百炼配置。生产 Keycloak 使用 [HTTPS 主机名和代理请求头](https://www.keycloak.org/server/reverseproxy)，不公开管理台。

### 百炼北京与数据外发范围

[主机设置](../../deploy/cloud/bailian.py)只接受同一个[北京工作空间](https://help.aliyun.com/zh/model-studio/base-url)。使用[独立的生产 API Key](https://help.aliyun.com/zh/model-studio/get-api-key/)，在百炼端限制可访问模型，确认出口 IP 符合白名单。云端不启用 Ollama、本机向量模型或 ONNX 重排。Tesseract 在 Worker 上执行 OCR，Milvus、etcd 和独立向量 MinIO 留在本机。

| 通道 | 外发触发条件与载荷 | 目的端 |
| --- | --- | --- |
| [text-embedding-v4](https://help.aliyun.com/zh/model-studio/embedding-interfaces-compatible-with-openai/) | 索引、重建与补索引会发送合同文本分块，可能包含 OCR 文本。需要向量查询且缓存未命中时发送检索文本。每批最多 10 条，1024 维 | `/compatible-mode/v1/embeddings` |
| [qwen3-rerank](https://help.aliyun.com/zh/model-studio/rerank) | 触发重排时发送查询、已授权的候选段落及排序指令。候选可能多于最终引用。连接异常或超时可能在已有预算内重试一次，每次单独计量 | `/compatible-api/v1/reranks` |
| qwen3.7-flash 主题解析 | 仅在当次明确授权后发送问题和固定分类指令，可能早于检索 | `/compatible-mode/v1/chat/completions` |
| qwen3.7-flash 辅助选句 | 仅在当次单独授权后发送问题、候选证据句、引用编号，比较时还可能包括已复核的期限事实和候选关系 | 同上 |

两项 [Qwen 授权](../architecture/analysis.md)默认关闭，翻页与追问不继承。关闭两项不会阻止向量或重排请求。三类接口都不直接上传原件、扫描图或凭据文件，文本本身仍可能含有姓名、合同金额等敏感信息。健康检查和监控抓取不发起模型请求。禁用其他摘要模型入口。

### 首次录入和轮换

在 `/opt/docpilot` 下由管理员执行。新环境将 `BAILIAN_WORKSPACE_ID` 设为北京业务空间 ID，传入参数的只有 ID。也可以只在服务器 `/etc/docpilot/cloud.env` 中保存 ID 并省略参数。按终端隐藏提示输入 Key。不要把 Key 写入环境变量、命令参数或提交到 Git。

~~~sh
python3 -EsB deploy/cloud/ops.py configure-bailian --workspace "$BAILIAN_WORKSPACE_ID"
~~~

若未发布的主机已填旧的向量 Key，先确认它属于指定生产空间且是独立生产凭据。改用 `python3 -EsB deploy/cloud/ops.py migrate-bailian-key --workspace "$BAILIAN_WORKSPACE_ID"`。命令在主机本地创建并验证密钥文件，原子替换配置时移除旧的三个向量设置，保留其余凭据。迁移完成后检查编辑器备份并按需轮换。首次录入与迁移均拒绝覆盖已启用的环境。

`/etc/docpilot` 由 root 持有，权限 0700。`bailian.key` 属主 root、组号 18912、权限 0440。仅 API 和文档 Worker 通过额外组以只读方式挂载为 `/run/secrets/bailian`。Worker 仅配置向量接口，共用 Key 意味着它在供应商侧也具备这枚 Key 的全部权限。初始化、迁移、前端和监控容器不挂载该文件。密钥与部署私有配置单独托管，不能靠恢复业务快照找回。

轮换时保留旧 Key 有效，准备同一空间的新 Key。上线后的操作需预留维护窗口。通过可信交互式 SSH 执行下列命令。

~~~sh
python3 -EsB deploy/cloud/ops.py rotate-bailian-key
~~~

未发布时只换文件。运行中先暂停 API、等队列排空，再停止文档 Worker。替换文件后强制重建 Worker 与 API，使只读绑定指向新文件。队列未清空时恢复 API 并保留原凭据。启动或健康检查失败时尝试恢复原凭据，恢复失败则保留维护标记及事务记录。中断后核对凭据版本和事务，再决定恢复。**健康检查不证明新 Key 具备模型权限。** 另行授权后用合成数据验证三个模型，再撤销旧 Key。若鉴权失败，旧 Key 仍有效时可再次轮换回原值。禁止直接覆盖运行中挂载的文件。

### 备份仓库

本机仓库适合处理误删和升级失败。若备份和业务数据共用系统盘，整盘损坏、实例释放或主机失陷可能导致两份数据同时丢失。需要整机恢复能力时，将副本保存到独立存储，并验证可以在另一台主机恢复。

本机示例使用 `/var/backups/docpilot/restic`，该目录及上级 `docpilot` 目录归 root 所有，权限 0700。仓库路径必须为绝对路径。使用单独生成的高强度口令，写入 `/etc/docpilot/restic.password`，权限 0600。口令和仓库分开存放，另行安全保管恢复口令。

~~~ini
RESTIC_REPOSITORY=/var/backups/docpilot/restic
RESTIC_PASSWORD_FILE=/etc/docpilot/restic.password
~~~

冷备开始时，脚本为暂存文件和本地仓库的新快照分别按估算数据量的 125% 计算空间。同一文件系统要同时容纳两份，仓库所在文件系统另留 15% 容量，至少 512 MiB。归档完成后用实际文件大小复核仓库空间。空间不足会中止备份，不自动删除历史快照。这是容量预检，仍需监控并发写入、稀疏文件展开及历史快照增长。恢复到单独目录还需预留一份解包空间。

把配置写入 `/etc/docpilot/restic.env`，权限 0600，每行 `KEY=value`，原始值不带引号。必需键为 `RESTIC_REPOSITORY` 和 `RESTIC_PASSWORD_FILE`。支持 `AWS_ACCESS_KEY_ID`、`AWS_SECRET_ACCESS_KEY` 和 `AWS_DEFAULT_REGION`。不要复用主机的 MinIO 实例做唯一备份。另行离线托管原始部署密钥、私有配置和经审核的安装包。

下例只适用于全新空仓库。已有仓库跳过初始化。`check-repository` 检查元数据并读取 5% 数据，完整恢复验证另行执行。

~~~sh
cd /opt/docpilot
while IFS='=' read -r name value; do
  case "$name" in
    RESTIC_REPOSITORY|RESTIC_PASSWORD_FILE|AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|AWS_DEFAULT_REGION)
      export "$name=$value" ;;
  esac
done < /etc/docpilot/restic.env
restic init
python3 -EsB deploy/cloud/ops.py check-repository
~~~

### 受限发布账号

创建独立 `docpilot-deploy` 账号，禁止密码登录和 Docker 组成员资格。将密钥限制为下列固定命令。公钥文件建议由 root 管理，不允许该用户自行添加其他入口。使用 `visudo -cf` 校验独立 sudoers 配置。

~~~text
restrict,command="sudo -n /opt/docpilot/deploy/cloud/receive.sh" ssh-ed25519 <部署公钥>
~~~

~~~text
docpilot-deploy ALL=(root) NOPASSWD: /opt/docpilot/deploy/cloud/receive.sh ""
~~~

主机程序只接受固定的仓库、两个摘要、版本、提交、目标地址、配置指纹和临时拉取凭据。安装公钥后先用专用密钥连接并关闭标准输入，检查固定命令在禁发时返回退出码 78 和 `DocPilot release disabled`。首次安装前由主机管理员将 `bootstrap <已确认的40位提交>` 写入 `/etc/docpilot/enabled`，权限 0600。首次成功后，经授权改为单行 `deploy`，才可接收日常更新。禁发时移走此文件。首次安装失败要先查看容器状态及事务记录。仅当确定是同一次未完成的空环境安装并修正故障后，执行 `python3 -EsB deploy/cloud/ops.py resume-bootstrap`。不得在有数据的环境重新生成凭据。

## 首次安装和验收

1. 安装时先验证目标、配置、镜像平台及 OCI revision 和 Restic 可读性。拒绝同名项目、网络或卷。服务器仅拉取摘要镜像，禁止现场构建。
2. 启动 PostgreSQL、Redis、RabbitMQ、MinIO 与 etcd。初始化 Milvus 数据目录和访问控制，创建专用集合。一次性容器持有管理员令牌，API 用只读账号，合并 Worker 另有 Upsert 权限。初始化原件桶、版本控制和最小读写策略。
3. 执行数据库迁移并核对镜像内 Alembic head。启动生产 Keycloak、API、前端、Relay、Worker、队列指标和监控。仅在 HTTPS 模式，Caddy 自动申请、持久化及续期证书，管理员需检查 DNS、证书链和有效期。
4. 程序核对实际镜像、所选入口的首页、就绪接口、OIDC issuer、授权及令牌端点、匿名拒绝、内部依赖、队列和监控。`/metrics`、`/health/dependencies` 及内部接口不对外代理。成功后解除业务维护标记。
5. 经授权后，在服务器本地用 `docker exec -it docpilot-prod-keycloak-1 /opt/keycloak/bin/kcadm.sh` 管理身份。先建立长期管理员并停用临时引导管理员。新建云端用户需明确指定真实的 Keycloak 用户 ID，按[首次绑定步骤](README.md#开通登录)在 `docpilot-prod-api-1` 中执行 bootstrap。不要按同名用户猜测 `sub` 或重新绑定 Alice。
6. 在隔离租户核对登录、上传、OCR 待复核、历史原件、双份摘要、向量命中、撤权和越权。记录来源范围、版本指针和审计。用合成文件完成首份备份和独立恢复后再接入业务数据。

## 运维、备份与回退

以下命令从 `/opt/docpilot` 运行。`backup` 和 `rollback` 均需维护窗口。

~~~sh
python3 -EsB deploy/cloud/ops.py verify
python3 -EsB deploy/cloud/ops.py backup
python3 -EsB deploy/cloud/ops.py restore-copy "$SNAPSHOT_ID"
python3 -EsB deploy/cloud/ops.py retention-preview
python3 -EsB deploy/cloud/ops.py rollback
~~~

- **备份**先验证仓库和运行状态，进入维护模式，停 API，等待运行中和排队任务、Outbox、主队列与未确认消息清零。人工复核记录、死信和审计保留。核对原件后停止相关写入服务。使用 pg_dump 分别导出合同及身份库，同时冷备原件卷、合同对象卷、RabbitMQ、Milvus、etcd 和向量对象卷。只读取归属本项目且无运行中挂载者的本地卷。加密快照写入后回读清单。备份不包含可重算的 Redis 缓存、监控时序数据或证书私钥。
- **恢复副本**传入完整快照 ID。Restic 校验数据后，在 `/var/lib/docpilot/recovery-<ID>` 中核对文件集合、SHA256、归档路径和数据库格式。只接受新目录。操作中断时检查未清理的 `cold-*` 私有明文暂存目录。恢复到新主机时，先安装同一版受信配置并恢复私有配置、仓库口令，准备空的 0700 状态目录。无需启动线上栈即可执行 `restore-copy`。
- **恢复演练**在断网副本使用同版本镜像和全新卷，分别以 `contracts`、`identity` 账号执行 `pg_restore --no-owner --no-acl --exit-on-error`。对应的六个 tar 只还原到各自的全新空卷，保留 UID、GID 及 RabbitMQ 主机名。核对 `manifest.json` 中的版本与计数、用户绑定、授权、原件摘要、桶版本、当前版本、待复核及死信。使用[原件与向量检查](operations.md)验证可读性和检索。覆盖生产库前必须另行确认恢复点、恢复后新增写入及处置范围。
- **应用回退**只恢复上一个成功版本的应用镜像，保留 SQL、身份、原件、队列和向量。备份失败时不切换候选。候选失败时按旧摘要重新启动并复查。回退失败保留 503 维护标记及 `transaction.json`。断电或 SSH 中断后，先检查事务、旧镜像和数据库版本。确认 SQL 与当前记录一致后由管理员执行 `python3 -EsB deploy/cloud/ops.py recover`。若版本不符，先完成数据核对和人工处置。
- **迁移**默认只接受与当前数据库同版本的日常候选。新迁移须在恢复副本演练旧版读取、升级、新版读取和旧版再次读取。主机管理员将精确审批记录写入 `/etc/docpilot/compatible.json`，包含 `from`、`to` 两个迁移版本、候选 `revision`、旧版 `prior` 两个完整 SHA 以及 `previous_image_tested: true`。脚本不会执行 Alembic downgrade。删除字段、改卷、更新中间件、改变身份配置等操作需单独维护计划，应用 CD 不会自动替换主机配置。
- **保留周期**预览按日 7、周 4、月 3 计算。预览不删除快照。定期复核可恢复性、容量和保留要求后，再由管理员决定是否清理。

### 定时器与监控

主机采集和冷备使用[两组独立的 systemd 单元](../../deploy/cloud/systemd/)。分别核对主机文件与受审版本，检查已有单元及覆盖文件。按启用范围将每组的 service 和 timer 以 0644 安装至 `/etc/systemd/system/`，再执行 `systemctl daemon-reload`。

1. 主机采集可单独启用。先执行 `systemctl start docpilot-metrics.service`，确认采样成功后执行 `systemctl enable --now docpilot-metrics.timer`。等两个采样周期，确认 Prometheus 四个目标在线、采样年龄低于 150 秒，容器在线数与 CPU、内存序列数符合实际。只在内部网络检查 Prometheus。
2. 冷备先在批准的窗口手工执行一次，核对快照、维护状态、原版本健康和独立恢复结果。日常窗口另行确认后才执行 `systemctl enable --now docpilot-backup.timer`。默认北京时间 03:00 执行，错过窗口不补跑。单次备份不代表已启用周期保护。最近快照超过 30 小时会触发告警。
3. 冷备期间 API 停止，仍在运行的前端会因就绪探针依赖 API 而失去健康状态。恢复时先等 API 等服务就绪，再短时重试前端检查。若失败，先检查事务、数据库版本、快照清单和容器健康，再按上文恢复。禁止手动删除维护标记、事务或卷。

Grafana 的云端上限和内存加交换空间上限均为 768 MiB。Compose 要求其本机 `/api/health` 返回数据库正常，随后发布程序从 API 网络复核。已运行的旧容器即使在线调过相同配额，也需要在受审的主机变更窗口同步配置、复核指纹并按计划重建，才能应用新的健康检查。保留原仪表盘卷，先验收空卷冷启动与保留卷重建。应用镜像发布不自动替换基础设施。

Grafana 通过 SSH 转发至主机回环 8312。现有 `contract-ops` 仪表盘配合 `docpilot-host` 查看服务、任务、容器 CPU、内存、磁盘和最近备份。宿主机定时写入只读指标，不挂载 Docker socket 到容器。Alertmanager 默认仅本地记录。经确认后独立配置外部告警接收方并演练送达。

[百炼仪表盘](../../deploy/cloud/models.json)使用 Prometheus 采集的 API 与文档 Worker 指标。Worker 的 9468 只在内部网络使用。按 job、model 和 stage 区分模型与各阶段。`enterprise_model_calls_total` 按物理尝试及结果计数，`enterprise_model_call_seconds` 记录延迟，`enterprise_model_tokens_total` 累加供应商报告的用量。没有可靠 Token 数据时增加 `enterprise_model_usage_unknown_total`，不能把未知当零。原有 Qwen 专项指标与统一指标存在重叠，不能相加。仪表盘累计值随进程重启归零，跨重启统计使用 `increase` 并注意抓取窗口。模型指标不含提示词、合同正文、访问令牌、用户及工作空间标识。

## 4 核 8 GB 容量验证

首轮使用单 API、单 Relay、单合并 Worker，限制 OCR 线程，限流和检索缓存分离。容器内存上限用于限制单进程异常，不能相加当成实际占用或容量承诺。Milvus 初始上限 2048 MiB 可由 `MILVUS_LIMIT` 调整。该试验值低于 [Milvus 单机官方整机要求](https://milvus.io/docs/prerequisite-docker.md)，需依据实测确认。不要直接套用东京实例的性能数字。

首发后在同规格隔离环境保存提交、镜像、配置、模型位置、云盘规格、CPU 指令集、向量规模和合成数据种子。分空载、日常查询、集中上传、OCR 和混合流量，冷暖缓存分开，固定窗口至少重复三轮。记录成功率、P50/P95/P99、429、排队、吞吐、CPU、可用内存、Swap、磁盘、网络和恢复时间。可用内存持续低于 512 MiB、磁盘低于 15%、发生 OOM 或日常 P95 增幅超过 20% 时停止升压并保留结果。

将来增加 Go API 时在入口按明确路径分流，独立镜像、数据库账号、迁移和队列。多副本前先核对共享原件、缓存密钥、幂等、授权及数据库总连接预算。对照实验时保持整机配额不变。拆出索引队列时同时调整 Relay、文档 Worker、索引 Worker 和队列采集器，不能仅打开 `reserved-split`。

## 隔离验证

在独立 Linux 测试机执行。确保具备足够 Docker 内存，避免与业务实例争用资源。以下测试只创建随机项目、内部网络和专用卷。仅 `--pull` 拉取预设基础镜像，应用测试镜像留在本机。

~~~sh
python3 -B -m unittest discover -s deploy/cloud/tests -v
shellcheck deploy/cloud/*.sh
docker build -f deploy/docker/Dockerfile.api -t docpilot-drill:api .
docker build -f deploy/docker/Dockerfile.frontend -t docpilot-drill:frontend .
python3 -B deploy/cloud/tests/drill.py --pull grafana models identity vectors storage edge tunnel rollback
python3 -B deploy/cloud/tests/drill.py workload
~~~

`grafana` 组分别在新卷和原卷上启动新的 Grafana 实例，核对实际 cgroup 限额、数据库就绪、无重启且无端口发布。`edge` 组会停止隔离 API，等前端进入不健康状态，再验证同一前端能恢复。存储组还运行[独立恢复探针](../../deploy/cloud/tests/restore_probe.py)，以无网络的临时 PostgreSQL 校验两库清单，并将六份归档流式解包到新目录核对内容。该探针的数据库目录仅有 320 MiB，适合小型演练。大库恢复和带原 UID、GID 的完整服务恢复仍应按上文另行安排。

`workload` 组在全新隔离项目用合成 Keycloak 身份和 PKCE 登录，只挂载虚构测试凭据。真实 Milvus 与 Tesseract 配合[离线接口替身](../../deploy/docker/model_fixture.py)运行[三轮固定负载](../../deploy/cloud/tests/synthetic_load.py)。每轮分别提交普通 DOCX、扫描 PDF 和并发上传的 DOCX，检查已知转录、原件回读和指定合同证据。输出每次耗时、任务尝试次数、限流和替身请求数。首轮含首次访问开销，后续轮次共享已热身的进程与递增的测试数据。计时不含人工复核等待、外网和付费推理。

[隔离测试](../../deploy/cloud/tests/drill.py)分组执行。模型组检查 API 和 Worker 只读挂载、Worker 监控、Tesseract 和初始化容器隔离。[合成合同测试](../../backend/tests/retrieval/test_bailian.py)使用真实客户端构造请求并在本机拦截网络，验证调用次数、延迟、Token 计量与选句授权。CI 不提交付费请求。身份组校验真实 Keycloak、数据库权限和两套 Redis。向量组校验实际 Milvus 初始化、写入和拒写。存储组创建合成 PDF，验证加密快照、两库还原及原件摘要。入口组用临时 CA 验证 HTTPS、OIDC 发现和维护开关。隧道组以静态响应代替 API 引导接口，用合成用户验证真实 Keycloak 登录、PKCE、回调限制和维护开关。回退组用真实前端容器制造启动失败，数据服务和备份步骤独立测试。云上实证还需 GitHub 审批、所选入口的实际登录和服务器恢复演练。
