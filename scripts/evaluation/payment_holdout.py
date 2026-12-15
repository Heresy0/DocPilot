"""Generate and score the frozen synthetic payment holdout through the contract API."""

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from scripts.development.demo import pdf
from scripts.evaluation.benchmark import _write_json, run_benchmark

SUITE = "contract-payment-holdout-v1"
GROUPS = (
    ("岚漪精仪有限公司", "漱桐机电有限公司"),
    ("岚漪精仪（苏州）有限公司", "荻岸检测有限公司"),
    ("霁棠信息有限公司", "栖砾技术有限公司"),
    ("梧临商贸有限公司", "苔渡物资有限公司"),
    ("南苇工控有限公司", "遥岬测控有限公司"),
    ("谧谷设施有限公司", "晞汀物流有限公司"),
)
TERMS = (
    ("25000.00", "CNY", "2029-03-01"),
    ("50000.00", "CNY", "2029-03-15"),
    ("60000.00", "EUR", "2029-04-01"),
    ("49999.99", "CNY", "2029-03-31"),
    ("65000.00", "USD", "2029-02-28"),
)

# These operative sentences and explicit distractors were authored and labeled before the first run.
# Each tuple places a sentence on one page and labels whether it is operative payment evidence.
DOCUMENTS = (
    ("conditional", (("如交接单经双方签字且发票无误，甲方应自两项条件均满足之日起18日内支付采购款。", True),)),
    ("nonstandard-wording", (("票据齐备并通过复核后，采购对价须在第九个营业日结束前划拨至卖方专用账户。", True),)),
    ("staged", (("合同生效后的第六个工作日前，甲方须支付合同额的百分之十五。", True),
                ("完成联合调试并取得合格确认后十四日内，甲方应支付合同价款的百分之五十五。", True),
                ("质保期满且无未完成事项时，甲方须在20日内支付余款。", True))),
    ("missing", (("甲方将在十二个工作日内返还检测夹具，返回地址见交接登记。", False),)),
    ("nonbinding", (("附件中的付款日仅用于预算测算，列示的第十日没有合同约束力。", False),)),
    ("conditional", (("买方于月底收到当月对账单后，应在次月第五个工作日前付讫已确认款项。", True),)),
    ("staged", (("采购订单确认之日起5日内，买方以电汇方式支付首期款。", True),
                ("买方在到货验明数量并完成入库后的下个自然月付款，付款日为该月二十日。", True))),
    ("nonstandard-wording", (("服务对价应在双方确认交付清册起十五个自然日内拨入乙方账号。", True),)),
    ("missing", (("未写入本协议的付款时间需另签补充文件，本次签署不产生具体付款日。", False),)),
    ("nonbinding", (("账单中印制的三日内支付字样属于样张，仅供格式测试。", False),)),
    ("conditional", (("若质检结论有争议，则待重新检验合格，买方应自新报告出具后22日内结算。", True),)),
    ("nonstandard-wording", (("采购方最迟在完工交验之后第八个自然日把采购费用汇至供应方。", True),)),
    ("staged", (("买方于首批设备签收后三个工作日内预付总价的百分之二十。", True),
                ("甲方应于全套设备安装验收后30日内支付其余采购价款。", True))),
    ("nonbinding", (("本采购预测表的‘验收后付款’文字是编制模板，双方不以本表承担资金义务。", False),)),
    ("missing", (("到货后需点验附属配件，承运方在确认后两日内反馈异常。", False),)),
    ("conditional", (("付款金额以双方盖章确认的无争议部分为准，该部分应在开票后17日内支付。", True),)),
    ("nonstandard-wording", (("买方须在收到原始凭证后的第十一日将对价划入乙方结算专户。", True),)),
    ("staged", (("乙方办妥预付款保函后，甲方须于7个工作日内支付总额的百分之十。", True),
                ("每批验收单盖章后21日内，由买方支付该批货款的百分之八十。", True),
                ("质量保证期届满并收到发票后40日内，甲方须支付剩余的百分之十。", True))),
    ("missing", (("本页只登记经办人和票据编号，未载明款项的到期时点。", False),)),
    ("nonbinding", (("签收凭证所印‘收到后付款’由乙方单方预填，甲方对此不作承诺。", False),)),
    ("conditional", (("如预定支付日适逢非工作日，甲方须于其后的第一个工作日足额付款。", True),)),
    ("nonstandard-wording", (("交割完成并签发结单后，采购对价不得迟于第十个营业日兑付。", True),)),
    ("missing", (("合同确认仅适用于本次到货数量，物流回执须于两日内发送。", False),)),
    ("staged", (("首次使用确认书签章后五日内，甲方按约定价格预付三成。", True),
                ("最终性能核验合格后25日内，甲方应将尾款汇入本合同列明账户。", True))),
    ("nonbinding", (("发票上的付款提醒由系统默认生成，其中七日期限并非双方的书面约定。", False),)),
    ("conditional", (("发票有误时重新开票，买方应在收到更正后的发票之日起19个工作日内付款。", True),)),
    ("nonstandard-wording", (("买方应在签批交割凭证后的第十三日以前，将货物对价解付至乙方指定账号。", True),)),
    ("conditional", (("保修检查合格且应退资料均已归还后，甲方须在28日内结清账面尾款。", True),)),
    ("missing", (("标注的七个营业日是备件发运时间，费用账目由双方另行协商。", False),)),
    ("nonbinding", (("示范条款写作‘月底结算’，但这一示范文本未被双方采纳。", False),)),
)

QUESTIONS_BY_CATEGORY = {
    "conditional": "付款触发条件和付款期限写在哪里？",
    "nonstandard-wording": "请找出采购合同对付款时间的约定。",
    "staged": "分次付款的各阶段条件分别是什么？",
    "missing": "合同原件是否约定了付款期限？",
    "nonbinding": "这些文字是否构成有效的付款安排？",
}


def _number(index):
    return f"CH-{index:02d}"


def _group_numbers(group):
    return tuple(_number(group * len(TERMS) + slot) for slot in range(1, len(TERMS) + 1))


def _gold_queries(current, histories):
    questions = []

    def add(case_id, category, endpoint, payload, numbers=(), *, status=200, historical=None):
        echo_versions = {number: 1 if historical == number else current[number] for number in numbers}
        questions.append({"id": case_id, "category": category, "method": "POST" if endpoint == "compare" else "GET",
                          "endpoint": endpoint, "payload": payload, "expected_status": status,
                          "expected_numbers": list(numbers), "expected_versions": echo_versions, "truncated": False})

    def compare(case_id, category, payload, numbers=(), **options):
        add(case_id, category, "compare", {"question": "比较合同对付款条件和期限的约定。", **payload}, numbers, **options)

    for index, (category, _) in enumerate(DOCUMENTS, 1):
        number = _number(index)
        compare(f"single-{number}", category,
                {"question": QUESTIONS_BY_CATEGORY[category], "contract_numbers": [number]}, (number,))
    for number in histories:
        compare(f"history-{number}", "history", {"question": "旧版本约定何时付款？", "contract_numbers": [number],
                                                  "historical_number": number}, (number,), historical=number)
    for group, (company, supplier) in enumerate(GROUPS):
        compare(f"company-{group + 1}", "entity", {
            "question": f"与{company}签署的合同，分别在什么条件下付款？",
        }, _group_numbers(group))
        if group < 3:
            add(f"supplier-{group + 1}", "entity", "contracts", {"party": supplier}, _group_numbers(group))

    compare("secondary-region-exact", "entity", {"party": GROUPS[1][0]}, _group_numbers(1))
    compare("near-name-prefix-only", "entity", {"party": "岚漪精仪"})
    compare("unregistered-region", "entity", {"question": "与岚漪精仪（无锡）有限公司签署的合同怎样付款？"})
    compare("wrong-counterparty-with-correct-id", "entity", {"party": GROUPS[1][0], "contract_numbers": ["CH-01"]})
    compare("wrong-company-mentioned-in-body", "entity", {"party": "留样技术有限公司"})
    compare("wrong-counterparty-on-historical-version", "history", {"party": GROUPS[3][1], "contract_numbers": ["CH-16"],
                                                                       "historical_number": "CH-16"}, status=404)

    group_filter = {"party": GROUPS[0][0]}
    add("exact-threshold", "filter", "contracts", {**group_filter, "minimum_amount": "50000.00", "currency": "CNY"},
        ("CH-02",))
    compare("one-cent-above", "filter", {**group_filter, "minimum_amount": "50000.01", "currency": "CNY"})
    compare("inclusive-expiry-edges", "filter", {**group_filter, "expires_from": "2029-03-01", "expires_to": "2029-03-31"},
            ("CH-01", "CH-02", "CH-04"))
    compare("excludes-other-currency", "filter", {**group_filter, "minimum_amount": "60000.00", "currency": "EUR"},
            ("CH-03",))
    add("reversed-range", "filter", "contracts", {**group_filter, "expires_from": "2029-04-01", "expires_to": "2029-03-31"},
        status=422)

    compare("explicit-public-with-denied", "permission", {"contract_numbers": ["CH-01", "CH-RESTRICTED", "CH-FOREIGN"]},
            ("CH-01",))
    compare("only-denied-ids", "permission", {"contract_numbers": ["CH-RESTRICTED", "CH-FOREIGN"]})
    for number in ("CH-RESTRICTED", "CH-FOREIGN"):
        compare(f"denied-history-{number}", "permission", {"contract_numbers": [number], "historical_number": number},
                status=404)
        add(f"denied-detail-{number}", "permission", "detail", {"contract_number": number}, status=404)
        add(f"denied-file-{number}", "permission", "file", {"contract_number": number, "version": 1}, status=404)

    for number in histories:
        add(f"download-{number}-V1", "original", "file", {"contract_number": number, "version": 1})
    for number, version in (("CH-01", 2), ("CH-07", 1), ("CH-18", 1), ("CH-26", 2)):
        add(f"download-{number}-V{version}", "original", "file", {"contract_number": number, "version": version})

    compare("history-needs-one-contract", "validation", {"contract_numbers": ["CH-01", "CH-06"],
                                                              "historical_number": "CH-01"}, status=422)
    compare("wrong-contract-for-real-version", "validation", {"contract_numbers": ["CH-02"],
                                                                    "historical_number": "CH-01"}, status=404)
    compare("history-without-contract-selection", "validation", {"historical_number": "CH-01"}, status=422)
    return questions


def _write_document(output, manifest, labels, *, number, version, parties, terms, scope, clauses, index):
    company, supplier = parties
    amount, currency, expiry = terms
    kind = "procurement" if index % 2 else "service"
    title = f"{'现场仪器采购' if kind == 'procurement' else '维护验收服务'}合同 {number}"
    pages = [[title, f"合同编号：{number}", f"甲方：{company}", f"乙方：{supplier}",
              f"合同金额：{amount} {currency}", "签署日期：2028-11-16", f"到期日期：{expiry}"]]
    if index % 3 != 2:
        pages.append(["附件流转", "所有备件须在登记后的十三日内入库。",
                      "留样技术有限公司只负责提供未盖章的技术检查清单。"])
    quotes = []
    for text, operative in clauses:
        pages.append(["交易条件记录", text, "原件由档案保管人员统一编号。"])
        if operative:
            quotes.append({"page": len(pages), "text": text})
    pages.append(["期限与回执", "服务期限届满前应退回工具，交接回执由经办人签字。"])
    filename = f"{number}-V{version}.pdf"
    path = output / filename
    pdf(path, pages)
    manifest.append({"filename": filename, "number": number, "version": version, "title": title,
                     "scope": scope, "kind": kind, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                     "fields": {"party_a": company, "party_b": supplier, "amount": amount, "currency": currency,
                                "signed_on": "2028-11-16", "expires_on": expiry}})
    labels[f"{number}-V{version}"] = {"quotes": quotes, "pages": ["\n".join(page) for page in pages]}


def generate_corpus(output):
    """Write distinct synthetic PDFs and gold with stable UTF-8/LF JSON."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    manifest, labels, current, histories = [], {}, {}, []
    for index, (_, clauses) in enumerate(DOCUMENTS, 1):
        group, slot = divmod(index - 1, len(TERMS))
        number = _number(index)
        company, supplier = GROUPS[group]
        parties = (supplier, company) if index % 2 else (company, supplier)
        common = {"number": number, "scope": "public", "index": index}
        if slot == 0:
            histories.append(number)
            old_parties = ("霁浦测试采购有限公司", company) if number == "CH-16" else parties
            _write_document(output, manifest, labels, **common, version=1, parties=old_parties,
                            terms=("15000.00", "CNY", "2029-02-15"), clauses=((
                                f"样品签收后的第{6 + group}日为货款支付日，甲方须在当日支付全部价款。", True),))
        version = 2 if slot == 0 else 1
        _write_document(output, manifest, labels, **common, version=version, parties=parties,
                        terms=TERMS[slot], clauses=clauses)
        current[number] = version
    for index, (number, scope, days) in enumerate((("CH-RESTRICTED", "restricted", 2),
                                                  ("CH-FOREIGN", "foreign", 87)), 31):
        _write_document(output, manifest, labels, number=number, version=1, parties=GROUPS[0], terms=TERMS[0],
                        scope=scope, clauses=((f"甲方收到盖章账单后{days}日内支付价款。", True),), index=index)
    gold = {"suite": SUITE, "questions": _gold_queries(current, histories), "versions": labels}
    _write_json(output / "manifest.json", manifest)
    _write_json(output / "gold.json", gold)
    return manifest, gold


def run_holdout(output):
    """Run the normal migrated SQLite, worker and authorization evaluation."""
    output = Path(output)
    report = run_benchmark(output, corpus_factory=generate_corpus)
    gold = json.loads((output / "corpus" / "gold.json").read_text(encoding="utf-8"))
    categories = defaultdict(lambda: {"passed": 0, "total": 0})
    cases = {case["id"]: case["category"] for case in gold["questions"]}
    for result in report["results"]:
        category = cases[result["id"]]
        categories[category]["passed"] += not result["issues"]
        categories[category]["total"] += 1
        result["category"] = category
    report["categories"] = dict(sorted(categories.items()))
    report["manifest_sha256"] = hashlib.sha256((output / "corpus" / "manifest.json").read_bytes()).hexdigest()
    _write_json(output / "report.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("generate", "run"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.operation == "generate":
        manifest, gold = generate_corpus(args.output)
        print(json.dumps({"suite": SUITE, "pdf_versions": len(manifest), "checks": len(gold["questions"])}))
        return
    report = run_holdout(args.output)
    print(json.dumps({key: value for key, value in report.items() if key != "results"}, ensure_ascii=False))
    mandatory = ("http_status", "scope", "version", "citation_grounding", "file_digest")
    if any(report["metrics"].get(metric, {}).get("rate") != 1 for metric in mandatory):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
