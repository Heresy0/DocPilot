# 合同混合检索验收

用独立 Compose 项目启动干净的 PostgreSQL、RabbitMQ、Keycloak 和 Milvus。验收先以本地 BM25 发布五份合成合同的六个版本，再接入独立的向量集合为这些版本补建索引，通过真实 API 比较当前版本和历史版本。基础模式的 Worker、原件和权限路径一起参与验证。

## 可重复运行

从仓库根目录执行。默认使用 `enterprise-contracts-hybrid-ci` 项目和示例配置，`8012`、`8182` 必须空闲。

```sh
python -m scripts.evaluation.hybrid_smoke
```

已有工作台使用上述端口时，另备一份验收环境文件，设置空闲的回环端口及其对应浏览器和 OIDC 地址。使用以 `contracts-hybrid-` 开头的新项目名。默认使用独立网络中的确定性 Embedding、重排和选句协议夹具。验证过程会创建和移除临时 Keycloak 客户端，原件和测试数据留在该验收项目的数据卷中。

可通过 `--compose-override <文件>` 添加本机资源上限或已核验的独立子网。`--skip-build` 使用环境文件里指定的候选镜像。本机时钟有短时漂移时可用 `--token-age 15`，让已经通过正常鉴权的测试令牌等待满 15 秒后再请求。每轮使用独立项目及空合同库，已有验收数据可保留在原项目卷中。

已有本机 Ollama 与 `qwen3-embedding:0.6b` 时，可以在同一烟测中使用本机模型产生真实向量。重排和选句仍走隔离夹具。

```sh
python -m scripts.evaluation.hybrid_smoke --project contracts-hybrid-local --env-file tmp/contract-test.env --embedding-url http://host.docker.internal:11434/v1 --embedding-model qwen3-embedding:0.6b --collection contract_hybrid_local
```

## 通过条件

- 首次补建使六个已发布版本的向量批次在真实 Milvus 中完整可见。重复执行不重建，原分块指纹、任务尝试次数和当前业务版本指针一致。
- 在独立 Milvus 内模拟仅丢失合成合同 `HT-001` 历史 V1 的向量批次。带 `--verify-existing` 的补建恢复该批次，SQL 指针、分块、历史引用和原件字节一致。
- 补建前使用 BM25。补建后在线接口确认有该版本授权的向量命中，并走融合、重排和选句。当前版本比较仍得到 45 日、15 日和缺证三类结果。历史 V1 仍引用第 2 页的 30 日，原件下载字节一致。
- 混合模式下新增的续约 PDF 通过 RabbitMQ 文档任务发布，发布后即能核对其 Milvus 向量批次。续约对比核对自动续约、条件续约、不自动续约、缺证、两种版本引用和原件字节。该段用重排策略为授权原句评分，并复核付款返回相同来源。
- 第二个独立租户无法下载付款或续约的历史原件，也无法用指定 ID 把另一租户的合同纳入对比。
