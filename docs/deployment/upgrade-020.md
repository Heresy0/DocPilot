# DocPilot v0.2.0 升级与回退

适用范围为受保护的 release/docpilot、单机 SSH 隧道和已经核验的 v0.1.0。其他基线需重新演练。保留所有数据卷、Keycloak 主体和百炼只读挂载。首个跨版本切换用 [upgrade.py](../../deploy/cloud/upgrade.py)，后续同配置版本继续使用 [release.py](../../deploy/cloud/release.py)。

## 上线前

1. 核对候选提交、五个 linux/amd64 镜像摘要与主机配置摘要。仅接受此次 GitHub environment 人工批准的清单。应用入口仍只绑定回环，Grafana 保持 768 MiB。不要在主机运行根目录 Compose。
2. 从审核过的版本归档 deploy/cloud、deploy/compose、deploy/keycloak、deploy/monitoring、deploy/docker/originals-policy.json、deploy/docker/staging*、services/go 顶层和 migrations 下的 SQL。使用 Git 原始 LF 内容。新旧包同一文件系统分别存放，保留旧目录为 /opt/docpilot-v010。仅 root 可写。旧包和新包都须核对指纹。旧的强制 SSH 命令路径继续指向 /opt/docpilot。暂时关闭发布入口后才替换受信包。生产窗口外不得启动迁移。
3. 由 root 使用 async_stack.provision(PRIVATE) 一次性生成 /etc/docpilot/async。不得覆盖已有文件。父目录 0700，分别挂入各自的只读密码。另行保管主机凭据。核对正式原件卷 UID/GID 为 999，数据盘、Restic 仓库、主机内存和 SSH 主机密钥。将审核通过的完整候选 JSON 保存在 /etc/docpilot/approved-020.json，enabled 只允许单行 upgrade-020 加空格和完整提交 SHA。仅在 CI、离线演练及主机准备通过后批准 CD。
4. 客户端停写，确认旧任务、旧文档事件和队列排空。审批后受限命令核对目标并拉取候选镜像。旧包验证通过才关入口、停写，冷备两库与六卷。独立无网络 PostgreSQL 恢复、库存和卷摘要校验必须成功。恢复演练销毁临时副本并保留快照。每日定时器保持原状态。

## 交接和验收

- Go API 128 MiB，单份和批量各一条传输通道，暂存预算 2048 MiB。Import Worker 144 MiB，单份和批量独立订阅，只有它持有归档身份。Go Relay 80 MiB，单份、批量、文档独立确认。每项一个实例。Python 文档 Worker 保留 OCR、索引、发布。业务流见 [Go 说明](../../services/go/README.md)。
- 先停止并禁用旧发件进程自动重启。创建同一 MinIO 上的私有版本化暂存桶和分离的 RabbitMQ 账号。Alembic 升到 contract0008，新角色与 001–008 在主库维护事务内建立。先保持旧表。上传经 paused 切 async，核对文档路由和未发、租约、隔离，文档发布权经过 paused 交给 Go。导入和文档分别经 paused 切 shared，每一步检查排空。生产全程关门，双表过渡期测试只放在隔离库。不得复制或重发已登记操作。
- 检查五个镜像及进程、匿名接口 401、队列订阅、身份发现、Milvus、缓存和监控。核对旧库计数与快照，独立验收租户才可做已授权的合成调用。向量发送段落与检索文本，重排发送查询和候选段落。Qwen 解析与选句继续逐次单独授权。检查积压、死信、资源水位和文档就绪时间。回收或轮换临时发布许可。不得自动清理历史快照。

## 失败与恢复

候选探测失败时保留 transaction.json 与失败记录，停止候选写入和投递。确认没有未决操作后，先文档后导入逐项经过 paused 回到 legacy，交回 Python 发布权，最后撤销异步登记权。恢复旧应用并通过探测才重开。原表、共享表、回执、对象和数据库迁移全部保留，禁止执行 downgrade、清空队列或恢复快照覆盖新写入。若存在未决、延迟、隔离或租约，维持维护，排查原始操作 ID、候选、任务及事件，确认排空后再反向交接。跨配置回退后需将受信目录切回保存的旧包，核对 active.json 与实际 schema，Grafana 保持 768 MiB。首次跨配置发布不使用普通双镜像 rollback。重新上线必须单独复核已有角色和迁移状态。

同盘 Restic 无法覆盖系统盘整体丢失。恢复 v0.2 数据到空主机时还须重建角色、函数所有权和授权，并从独立保管位置恢复私有文件。仅有 pg_restore 的库存核对无法证明这些权限已恢复。
