# 本机合同模型部署

此配置为回环地址上的 V1 工作台提供独立 Milvus、ONNX 重排和本机 Ollama。向量库、对象存储、etcd 与重排容器共用未发布端口的内部网络。合同 API 和文档 Worker 通过内部网络访问 Milvus。它们通过 `host.docker.internal:11434` 访问 Docker Desktop 宿主机上的 Ollama。模型文件需要单独准备，容器运行时按只读方式挂载。

## 准备模型

在 Docker Desktop 宿主机的 Ollama 下载 `bge-m3:567m`，并用合成中文条款检查兼容 OpenAI 的 `/v1/embeddings`。重排模型使用 `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1` 的量化 AVX2 导出，运行主机需要支持 AVX2。配置 `CONTRACT_SUMMARY_STRATEGY=rerank` 后，系统用同一个模型单独评分已授权的完整付款或续约候选句，并从原文返回选中的句子。下载下面两个文件到同一目录并核验 SHA-256。相关文件由模型维护方发布。[冻结模型目录](https://huggingface.co/cross-encoder/mmarco-mMiniLMv2-L12-H384-v1/tree/9b8bd7b40e70f84c2444fa0f6545773ad74c2fa6)

| 目录内文件 | SHA-256 |
| --- | --- |
| `model_quint8_avx2.onnx` | `6c2513767fb63d008a4377bef7a7a3555433d9436342bb53e35a3a72ffc52d4b` |
| `tokenizer.json` | `3a56def25aa40facc030ea8b0b87f3688e4b3c39eb8b45d5702b3a1300fe2a20` |

```sh
docker build -f deploy/docker/Dockerfile.api -t enterprise-contract-platform:local .
docker build -f deploy/docker/Dockerfile.rerank -t enterprise-contract-reranker:local .
```

将[模型配置示例](../../deploy/compose/.env.local-models.example)复制为私有文件。示例中的 `./models` 相对于 `deploy/compose/` 解析。复用本机模型时请将 `CONTRACT_RERANK_ASSET_DIR` 指向已有目录的绝对路径，无需移动权重。填写随机重排令牌和对象存储密码，设置专用向量集合和可用 Docker 子网。部署命令用既有合同项目名和既有 `.env`，把模型配置作为最后一份环境文件，把 `compose.local-models.yaml` 作为最后一个 Compose 文件。身份服务、原件卷和 SQL 回退流程见[部署与验收](README.md)。

首发前先备份并恢复验证数据库与原件。启动独立模型服务并确认健康，执行合同迁移、初始化集合、历史版本补建，再切换应用和 Worker。用实际身份核对当前和历史版本、缺证结果、PDF 引用及下载。打开 Ollama 以供需用的本机模型保持可达。
