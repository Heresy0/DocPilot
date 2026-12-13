# 企业级合同档案管理与智能检索平台

在同一工作台里管理合同版本，按公司比较付款期限、违约责任、续约和解除条件。每个结论可以回到具体的合同、版本和原文位置。

[架构与五阶段清单](CONTRACT_PLATFORM_V1.md) · [从空环境部署](deploy/contracts/README.md) · [运行维护](deploy/contracts/operations.md) · [评测与限制](deploy/contracts/quality.md) · [持续集成](.github/workflows/contracts-ci.yml)

本分支代码包含通过隔离测试的第三阶段候选。可选的 [Qwen3.7-Flash 主题解析与选句](deploy/contracts/analysis.md) 需要单独配置，两个选项均默认关闭，每次提交独立授权。解析可在检索前发送问题，选句还会发送候选原句及用于比较的已复核期限。检索和重排沿用本地配置。

## 启动本机演示

需安装 Python 3.12、Docker Engine 和 Docker Compose v2。在仓库根目录运行以下命令，首次构建需要访问镜像源和软件包源。

```sh
python -m scripts.contract_quickstart
```

打开[合同工作台](http://127.0.0.1:18012/)，使用生成在 `.secrets/lab-demo/login.txt` 中的演示账号。Keycloak 使用 18182，Grafana 使用 [18312](http://127.0.0.1:18312/d/contract-ops)。启动程序创建独立项目和卷，默认启用 OCR、词法检索、双队列、对象存储、缓存与监控。混合检索另需准备本机模型和 Milvus，详见[模型部署](deploy/contracts/local-models.md)。

```sh
python -m scripts.contract_quickstart --action status
python -m scripts.contract_quickstart --action stop
python -m scripts.contract_quickstart --action start
```

## 工作台

| 入口 | 可以做什么 | 说明 |
| --- | --- | --- |
| 合同档案 | 建档、上传 PDF 和 DOCX、复核 OCR、修正字段、比较版本、关联补充协议 | [版本和格式](deploy/contracts/expansion.md) · [按复核条款筛选](deploy/contracts/verified-terms.md) |
| 智能检索 | 查找原文、跨合同对比、按币种汇总、在上次结果内追问 | [原文检索](deploy/contracts/full-text.md) · [综合分析](deploy/contracts/analysis.md) |
| 任务与记录 | 查看解析和索引进度、重试失败任务、核对查询证据、查看审计、管理库权限 | [操作与恢复](deploy/contracts/operations.md) |

例如，输入“比较明川科技有限公司的付款期限和违约责任”，核对逐份合同的原文，再追问“其中哪些合同有自动续约条款”。合同没有可用证据时，工作台会显示缺项。扫描页须复核后发布。智能分析中的生成选项默认关闭。

## 开发与验证

```sh
python -m pip install -r requirements-dev.txt
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -m pytest -q -m "not integration" -p no:cacheprovider
python -m scripts.contract_demo tmp/demo
```

[完整验证](deploy/contracts/quality.md)覆盖真实中间件、故障注入、混合检索和本机模型。测试资料由脚本生成。部署凭据、真实合同、模型权重及历史归档均不在此分支。当前[统一开发目录](README.md)同时包含知识库与合同源码，原独立分支 `codex/contract-platform` 及其提交历史保留。两套应用仍各自部署。
