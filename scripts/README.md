# 开发、评测与运维脚本

在仓库根目录操作，先按[开发指南](../docs/DEVELOPMENT.md)准备 Python 环境。阅读后端业务代码可直接进入 [FastAPI 应用](../backend/app/main.py)和 [Go 上传服务](../services/go/README.md)。

| 要做的事 | 从哪里开始 | 运行范围 |
| --- | --- | --- |
| 启动演示项目、生成合成文档 | [quickstart.py](development/quickstart.py) · [demo.py](development/demo.py) | 启动演示项目会使用 Docker |
| 核对字段、付款与条款提取 | [字段](evaluation/fields_eval.py) · [付款基准](evaluation/benchmark.py) · [付款留出集](evaluation/payment_holdout.py) · [其他条款](evaluation/clause_holdout.py) | [离线复现命令](../docs/evaluation/quality.md#复现)，每轮用新目录保存结果 |
| 验证混合检索和续约比较 | [hybrid_smoke.py](evaluation/hybrid_smoke.py) 调用 [ci_smoke.py](evaluation/ci_smoke.py) 和 [续约用例](evaluation/renewal_http_cases.py) | 需要[隔离服务](../docs/evaluation/hybrid-smoke.md) |
| 复测 PDF、DOCX、扫描件和跨合同问答 | [live_assessment.py](evaluation/live_assessment.py) 调用[语料生成](evaluation/mixed_corpus.py)、[评测执行](evaluation/mixed_eval.py)和[评分规则](evaluation/assessment.py) | 需要隔离服务，保留原题集、响应与追踪记录 |
| 检查上传、导入、消息投递和积压 | [上传验收指南](loadtest/README.md) · [第五阶段验收记录](../docs/architecture/go-async-results.md) | 离线检查可单独执行，故障注入、清理与压测仅限合成数据实验 |
| 制作交付物、准备服务配置、演练恢复 | [artifacts.py](operations/artifacts.py) · [service_secrets.py](operations/service_secrets.py) · [recovery_drill.py](operations/recovery_drill.py) | 先核对[运行维护说明](../docs/deployment/operations.md)中的环境和数据边界 |

[paths.py](paths.py) 集中定义仓库内共享路径。实验配置、令牌、原始数据和运行结果保存在各自的本地目录，复现时使用相应版本的代码和合成数据。
