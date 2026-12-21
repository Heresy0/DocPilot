# DocPilot v0.2.1 暂存回收、恢复与回退

仅供 SSH 隧道单机从 [v0.2.0](upgrade-020.md) 升级。保留 2048 MiB 配额、所有卷、账户、索引、百炼只读挂载和 Qwen 逐次授权。全程使用受信主机包和现有受限发布入口。不得从根目录启动 Compose。

## 审批前

- 在独立工作树检查 GitHub CI 和五个 linux/amd64 镜像摘要。核对环境审批人、发布分支保护、主机指纹、空闲磁盘和 Restic 仓库。对旧库按 [009 候选视图](../../services/go/migrations/009.sql) 的 SELECT 做只读汇总，并以暂存专用身份核对版本、删除标记和未完成上传。禁止在日志中写入对象键、回执或凭据。
- 维护窗口需覆盖队列排空、短暂停服、两库六卷冷备、离线恢复和健康检查。确认切换、首次回收的范围与定时清理授权。付费模型验收单独计量和授权。保持每日自动冷备关闭。
- 仅在授权后关闭发布入口，按 [旧版打包范围](upgrade-020.md) 取 Git 原始 LF 文件，包含 cloud/tests/restore_probe.py 和 cloud/systemd。旧目录保留为 /opt/docpilot-v020，新目录为 /opt/docpilot。切换前后各自核对配置指纹。切换期间让主机采样指向实际活动版本，切换成功撤除临时配置。
- 原私有目录必须为 root 所有且权限 0700。只新增 async/pg_cleanup，使用独立的 24 字节随机数转 48 位小写十六进制，无换行，独占新建后设 0444 供非 root 单文件只读挂载。禁止重跑全量凭据初始化。复用现有 MinIO cleaner。仅允许 approved-021.json 中的完整候选清单，enabled 单行为 `upgrade-021 <完整提交>`。由审批人在 GitHub 手动放行。
- [升级程序](../../deploy/cloud/upgrade021.py) 核对旧版本、候选、维护锁、健康和队列。关入口后按旧栈停写，执行新的带权限快照并独立验证。确认恢复成功才添加 009 和专用登录角色。Alembic 保持 contract0008，选择器保持 async / go / shared / shared，不切换 Relay。首次部署只预览，恢复入口后撤销 enabled。保留旧程序及五个摘要。

## 回收范围和执行

清理账号只能读候选视图、调用固定搜索路径函数。MinIO 仅允许列举暂存版本和分片，在暂存前缀删除版本或中止上传。清理容器不挂正式原件、管理员或模型密钥，限 0.30 CPU、96 MiB、两个数据库连接。没有对外端口。

成功回执必须对应已成功的版本任务。保护活跃或仍可续传的会话、未决登记、未发布事件、隔离事件、死信和租约。分片归档、取消、拒绝与过期状态留五分钟静默期，异常接收等待十分钟。每批最多 500 个，先锁行比对修订、活动时间、对象键和资格。过期标记先提交，再删除历史版本、删除标记和精确键下的未完成分片。二次枚举为空才写 cleaned。回执、版本、原件、审计和任务都保留。中断后允许重试，不从清理结果推断或手改配额。

仅 root 在 /opt/docpilot 执行以下步骤。先单独执行预览，核对会话数、对象数及字节。手动执行绑定同一配置与同一批候选摘要，30 分钟失效，范围变化应重新核对。

```sh
python3 -EsB deploy/cloud/ops.py cleanup-preview
```

取得首次执行与定时授权后再运行以下命令。首次成功会写入配置绑定标记，未成功前定时模式拒绝清理。

```bash
python3 -EsB deploy/cloud/ops.py cleanup-apply
python3 -EsB deploy/cloud/ops.py cleanup-preview
install -m 0644 deploy/cloud/systemd/docpilot-cleanup.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now docpilot-cleanup.timer
systemctl list-timers docpilot-cleanup.timer
journalctl -u docpilot-cleanup.service -n 30 --no-pager
```

每小时随机延迟至多两分钟。与备份和发布共用主机锁，数据库另有会话锁。单次最多八批，满四分钟不再启动下一批，每批独立限时四分钟。失败两分钟后重试，45 分钟内最多三次启动。异常时先停 timer，检查维护标志、事件、数据库和 MinIO 连通性。首次中断重新预览，定时任务可重试。报告按成功返回的批次聚合，进程强杀导致的部分进度以数据库实时余额为准。

## 监控和验收

主机每分钟计算已用、剩余、可释放量、回收耗时、数量、失败和最近成功时间。用量按 bytes 乘以至少一次的传输次数计算。仅配额路径返回的 HTTP 429 进入专属计数器，Prometheus 在内部网络访问 uploads:9091。Grafana 的 docpilot-host 展示新增面板。

| 项目 | 触发条件 |
| --- | --- |
| 使用率 | 70% 持续 10 分钟、85% 持续 5 分钟、95% 持续 2 分钟 |
| 清理 | 连续失败两次持续 1 分钟，或 150 分钟未成功再持续 10 分钟 |
| 目录采样 | 采样超时或目录比账面大 512 MiB 持续 65 分钟 |
| 拒绝 | 15 分钟内出现配额拒绝，持续 1 分钟 |

恢复保留两分钟防抖。每小时至多一次 du，超时八秒，目录块量包含元数据、历史版本，不含共享 .minio.sys 中未完成分片。偏差仅作排查线索，不是精确账单或删除依据。使用 [离线演练](../../deploy/cloud/tests/drill.py) 的 async、storage、grafana、rollback 和 workload 组，验证失败重试、分批、两库恢复、告警恢复和并发续传。生产复核前后对比主体、权限、原件校验、任务、回执、合同版本、向量、队列和 OOM。仅在获批的验收租户追加约定的数据。

## 灾备与回退

- Restic 同一快照包含 contracts 和 identity、自有原件卷、含暂存桶和版本的 contract-object-data、broker、vector-data、vector-objects、vector-etcd。保留完整对象卷，不能只拷当前版本。新格式 pg_dump 保留对象所有者和 ACL，清单含会话、回执、分片、批次、派发、两张 Outbox、余额、队列视图、选择器及关键角色关系。旧无 ACL 快照只可还原数据，未验证授权不得接入业务。
- 从停写的一致快照执行 restore-copy 至新目录，核对清单和摘要。按 [恢复探针](../../deploy/cloud/tests/restore_probe.py) 先在隔离 PostgreSQL 重建无登录角色和互斥登记授权，再以管理身份恢复两库的所有者和 ACL。仅对已信任并验证的归档操作。独立检查登录角色、CONNECT、数据库密码、MinIO 用户和策略、RabbitMQ 账号、Keycloak 主体与客户端配置。恢复登录所需私有文件、Restic 密码及 SSH 凭据必须单独离线保管。未在冷备中保存这些主机文件。六卷在断网新环境用相同版本重建，逐个验证对象版本、分片、原件摘要和向量检索，未核对前禁止接入真实队列或打开入口。
- 失败时保留事务日志。若已关闭入口，升级程序停止候选服务，按原包和原摘要恢复旧监控及应用。若存在未决事件，保持维护，先核实任务与积压。开门后需回退时先撤销 enabled，执行 `systemctl disable --now docpilot-cleanup.timer` 并等服务停止，再以 root 执行 `python3 -EsB deploy/cloud/ops.py rollback-021`。核对旧服务后恢复旧受信目录路径和采样，保留新目录及失败证据。不得删表、旧卷、事件或重放旧备份覆盖增量。已清理的暂存无需复原，v0.2.0 同样识别 cleaned。普通 rollback 仅适用于配置指纹相同的镜像回退。
- 本机仓库无法防御磁盘和整机损失。可考虑异地独立私有 OSS 仓库，用独立权限和密钥执行 Restic 快照复制，单独演练恢复。按[阿里云计费说明](https://help.aliyun.com/zh/oss/understanding-billing/)的本地冗余标准存储示例每 GB 每月 0.12 元，去重后 10 / 50 / 100 GB 对应约 1.2 / 6 / 12 元每月。另计请求、跨地域传输与恢复流量，按目标地域实价复核。此方案没有开通资源。
