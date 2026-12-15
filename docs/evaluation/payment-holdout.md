# 付款条款留出评测 V1

`contract-payment-holdout-v1` 新增 77 项检查，包含 32 份合成档案和 38 个文本 PDF。30 份档案对评测读者可见，6 份有历史版本，另外两份分别测试同租户受限库和跨租户权限。案例编号使用 `CH-`。公司、合同和金标均独立于现有的 45 项 `CB-` 回归检查。

付款正例覆盖非标准动词、多个付款阶段、凭证更正后起算及付款日顺延。负例覆盖缺少条款、预算预估、样张文字、单方预填和未被采纳的示范条款。档案核验覆盖近名公司、甲乙方匹配、正文提及的第三方、金额和日期边界、历史版本中的交易方变化、错误的合同和版本组合、两个授权边界及原件哈希。

## 复现

```powershell
.\.venv\Scripts\python.exe -m scripts.evaluation.payment_holdout generate --output tmp/contract-payment-holdout-corpus
.\.venv\Scripts\python.exe -m scripts.evaluation.payment_holdout run --output tmp/contract-payment-holdout
.\.venv\Scripts\python.exe -m pytest -q backend/tests/evaluation/test_payment_holdout.py backend/tests/evaluation/test_benchmark.py
```

`run` 在隔离 SQLite 中应用迁移，经合同 API 建档、上传，由真实 PDF Worker 生成分块，再使用合成读取身份对照金标。运行配置使用本地 BM25 和进程内 Worker 调度。报告 `report.json` 保留每项 HTTP 状态、失败断言、分类汇总及所用配置。需要在独立部署重放时，可用 `generate_corpus` 搭配已有的 `seed_corpus` 和 `evaluate_corpus`，通过具备相同角色的测试客户端上传和查询。

首次运行前生成并冻结了 `gold.json` 和 `manifest.json`。两者的 UTF-8/LF SHA-256 分别为 `1619d8d81d94f8bfedb9f0ccbcbc4044447b3cf0f74c9a825be736b6e03445c2` 和 `cf2411ef9a378ffa7803ce2b9a5184a8f08b3c29fc0c88c118101a8233795f92`。专项测试校验这两个指纹和结构性指标。

## 已发布 V1 的首次词法结果

首次完全通过 58/77 项。修复后同集回归通过 77/77 项。下表保留首次留出成绩。

| 指标 | 通过 |
| --- | --- |
| HTTP 状态 | 77/77 |
| 合同范围 | 56/56 |
| 版本及版本 ID | 92/92 |
| 返回引用与对应原页一致 | 67/67 |
| 金标原句召回 | 54/66 |
| 金标原句与页码召回 | 54/66 |
| 正确判定缺证 | 14/27 |
| 权限检查 | 8/8 |
| 下载 PDF 哈希 | 10/10 |

12 次漏检涉及 5 份合同，其中包括用「划拨」「兑付」「解付」表达付款，以及以自然月和每月指定日期描述第二期款。13 次误取涉及 6 份合同，正文中的措辞分别来自预算、样张、模板、单方预填、默认提醒和未采纳示范条款。返回引用与原页匹配的检查只核对来源，相关性通过金标召回和缺证判定单独计分。首次结果用于记录付款识别边界，本轮保持付款识别逻辑和金标不变。
