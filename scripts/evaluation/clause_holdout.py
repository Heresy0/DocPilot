"""Run independent frozen synthetic termination and breach holdouts against the contract API."""

import argparse
import hashlib
import json
from pathlib import Path

from scripts.evaluation.benchmark import _add_pdf, _write_json, run_benchmark

# Each record has its own question and pre-labeled operative excerpts. False labels describe
# unrelated, absent or nonbinding terms. The two topics use distinct contracts and gold files.
RECORDS = {
    "termination": (
        ("采购方什么时候可以提前解除合同？", (
            ("供应方累计两次拒绝整改的，采购方有权提前解除本合同。", True),
            ("乙方在入场后可终止临时通行证的办理。", False),
        )),
        ("提前终止协议要提前多少天书面通知？", (
            ("任一方拟提前终止本协议，应在终止日二十五日前书面送达通知。", True),
        )),
        ("双方是否可以单方解约？", (
            ("验收期间，任何一方无权单方解约。", True),
        )),
        ("解除合同需要两方签字吗？", (
            ("经双方授权代表共同签字确认后，方可解除本补充协议。", True),
        )),
        ("出现哪种情况合约会自动终止？", (
            ("关键许可被吊销之日，本合约自动终止。", True),
        )),
        ("解除后如何处理借用器材？", (
            ("本合同解除后，受托方应在七个工作日内交回所有借用器材。", True),
        )),
        ("Can the customer terminate the agreement for cause?", (
            ("The customer may terminate this agreement if an interruption lasts eight consecutive days.", True),
        )),
        ("协议有没有提前解除的约定？", (
            ("双方没有单独的提前解除条款，效期登记在首页。", False),
        )),
        ("能否按附件示例解除合同？", (
            ("索引中的‘任一方可以解除本合同’为排版示例，仅用于确认印刷格式。", False),
        )),
        ("本合同规定了什么解除条件？", (
            ("本合同于二零三一年九月三十日届满，技术团队可以停止巡检服务。", False),
            ("门岗应在收到更新清单后终止旧通行证。", False),
        )),
    ),
    "breach": (
        ("逾期付款的违约金如何计算？", (
            ("客户逾期付款的，每日按未付金额的万分之三承担违约金。", True),
        )),
        ("供应商不按时交货，赔偿责任怎么规定？", (
            ("供应商超过约定交付日期十日仍未交货的，应赔偿采购方实际发生的复检费用。", True),
        )),
        ("因为客户原因延期，供应商是否免责？", (
            ("交付延迟由买方提供的场地不符合交接标准造成的，供应商不承担违约责任。", True),
        )),
        ("合同有累计赔偿责任上限吗？", (
            ("服务商除因故意造成的损失外，累计赔偿责任不超过本次服务价款的两倍。", True),
        )),
        ("出现质量违约后如何补救？", (
            ("供货方违反本协议质量保证义务的，应在收到书面异议后六日内维修或者更换。", True),
        )),
        ("哪种情况视为根本违约？", (
            ("服务中断累计超过九个工作日的，视为根本违约。", True),
        )),
        ("What are the damages for late delivery?", (
            ("For each week of late delivery, the supplier shall pay liquidated damages of two percent of the order value.", True),
        )),
        ("合同有没有约定违约责任？", (
            ("双方未约定任何违约责任或赔偿方式，后续事项以补充文件为准。", False),
        )),
        ("合同有约定逾期罚款吗？", (
            ("采购平台展示的‘每日支付违约金’属于样张，不作为本合同依据。", False),
        )),
        ("违约金的起算日是什么？", (
            ("款项在买方签收票据后十八日内结清，物流班次由供货人员自行安排。", False),
            ("违约金备注栏由归档人员录入编号。", False),
        )),
    ),
}

HISTORICAL = {
    "termination": "供货方收到整改通知后十二日仍不改正的，采购方方可书面解除本合同。",
    "breach": "客户逾期付款的，应按未付金额每日千分之一计付违约金。",
}

COMPANIES = {
    "termination": ("桐汀器材有限公司", "弥屿检修有限公司"),
    "breach": ("澄砾工业有限公司", "遥灯仓配有限公司"),
}

FROZEN = {
    "termination": ("29213d23f6c0cdb4e3eebac8b4eb514399230aeeb14966b0c73ba4d37c20b021",
                    "080819dfa6954c3ac817d146c277d771a6cb57fbec414b758b9f662978c6ca3a"),
    "breach": ("907e6c42de7a60e1886c3f1f4b908bd41c4f9f52110f6e065f924d23c371f3bc",
               "e3e4fc63ca97f6f443a8d499419e6ef42f60dcff7ec24cf4e54c5583b9def91e"),
}


def generate_corpus(output, topic):
    output.mkdir(parents=True, exist_ok=True)
    suite = f"contract-{topic}-holdout-v1"
    versions, labels, questions = [], {}, []
    prefix = "CT" if topic == "termination" else "CBR"
    history = f"{prefix}-01"
    numbers = [f"{prefix}-{index:02d}" for index in range(1, len(RECORDS[topic]) + 1)]

    def add_pdf(number, version, scope, clauses, slot):
        _add_pdf(output, versions, labels, number=number, version=version, scope=scope,
                 parties=COMPANIES[topic], terms=("125000.00", "CNY", "2031-09-30"),
                 clauses=[line for line, _ in clauses], operative=[line for line, flag in clauses if flag], slot=slot)

    def add_question(case_id, question, expected, *, identifiers=None, historical=None, status=200):
        payload = {"question": question}
        if identifiers is not None:
            payload["contract_numbers"] = identifiers
        if historical is not None:
            payload["historical_number"] = historical
        questions.append({"id": case_id, "endpoint": "compare", "payload": payload, "expected_status": status,
                          "expected_numbers": expected, "expected_versions": {
                              number: 2 if number == history and historical is None else 1 for number in expected
                          }, "truncated": False})

    add_pdf(history, 1, "public", ((HISTORICAL[topic], True),), 1)
    for index, (number, (question, clauses)) in enumerate(zip(numbers, RECORDS[topic], strict=True), 1):
        add_pdf(number, 2 if number == history else 1, "public", clauses, index)
        add_question(f"single-{number}", question, [number], identifiers=[number])

    hidden_numbers = [f"{prefix}-91", f"{prefix}-92"]
    for number, scope in zip(hidden_numbers, ("restricted", "foreign"), strict=True):
        add_pdf(number, 1, scope, ((HISTORICAL[topic], True),), 1)

    question = "合同如何解除？" if topic == "termination" else "合同的违约责任如何规定？"
    add_question("history", question, [history], identifiers=[history], historical=history)
    add_question("across-archives", question, numbers)
    add_question("requested-scope-with-distractors", question, numbers[:3], identifiers=numbers[:3] + hidden_numbers)
    add_question("foreign-history", question, [], identifiers=hidden_numbers[-1:], historical=hidden_numbers[-1], status=404)

    gold = {"suite": suite, "questions": questions, "versions": labels}
    _write_json(output / "manifest.json", versions)
    _write_json(output / "gold.json", gold)
    digests = tuple(hashlib.sha256((output / name).read_bytes()).hexdigest()
                    for name in ("manifest.json", "gold.json"))
    if digests != FROZEN[topic]:
        raise RuntimeError(f"Synthetic {topic} holdout inputs do not match the frozen manifest and gold.")
    return versions, gold


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("generate", "run"))
    parser.add_argument("--topic", choices=RECORDS, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.operation == "generate":
        generate_corpus(args.output, args.topic)
        return
    report = run_benchmark(args.output, corpus_factory=lambda output: generate_corpus(output, args.topic))
    print(json.dumps({key: value for key, value in report.items() if key != "results"}, ensure_ascii=False))
    if report["clean_checks"] != report["checks"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
