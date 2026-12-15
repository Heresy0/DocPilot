"""A separate, deterministic synthetic evaluation set. Does not import application code."""
import hashlib
import json
from pathlib import Path

from docx import Document
from PIL import Image, ImageDraw, ImageFont

from scripts.development.demo import pdf

VERSION = "contract-mixed-64-v1"
GOLD = "25517d033dc813bc24b704184bafefc11eb78c96af7809143b3f0dfb84af6250"
TYPES = (("采购合同", "procurement"), ("技术服务合同", "service"), ("销售合同", "sales"),
         ("设备租赁合同", "lease"), ("软件许可合同", "license"), ("保密协议", "confidentiality"))
TOPICS = ("payment", "breach", "renewal", "termination")
QUESTIONS = {
    "payment": ("比较各合同的付款期限", "合同约定的付款时限是什么？", "请说明付款时间和起算条件"),
    "breach": ("违约责任具体怎么约定？", "对比各份合同的违约金", "查询违约责任条款"),
    "renewal": ("合同到期如何续约？", "有无自动续期条款？", "续约需要提前通知吗？"),
    "termination": ("在何种条件下能解除合同？", "比较终止条款", "有哪些解除权约定？"),
}
BUYERS = ("汀石信息有限公司", "瓯谷商贸有限公司", "明苇数科有限公司", "岭岑电力有限公司",
          "瑶泉建设有限公司", "滨秋设备有限公司", "泉芒设计有限公司", "碧原资产有限公司")
SUPPLIERS = ("咏池服务有限公司", "渚岸设计有限公司", "远森供应有限公司", "雨畦科技有限公司",
             "沉沙商贸有限公司", "黄栎软件有限公司", "云岫投资有限公司", "丰陌物流有限公司")
PAY = (
    "甲方在各批物资点验通过后{n}日内付清该批价款。",
    "买方应于取得完整结算单据之日起{n}个工作日内支付款项。",
    "双方签章后{n}个自然日内，甲方应汇付全部服务费。",
    "出租人交付设备后，承租方须在{n}日内将租金汇入指定账户。",
    "乙方开具合规发票后{n}日内，甲方应付款。",
    "甲方须在收到验收记录后{n}天内向乙方支付合同金额的85%。",
    "款项应于验收合格之日起第{n}日结清。",
    "The client shall remit payment within {n} days of final sign-off.",
)
BREACH = (
    "乙方未如期交付的，每日按未交付部分价款的万分之四支付违约金。",
    "未按约提交合格成果的，服务方须按合同总额的2%承担违约金。",
    "买方迟延付款，应按逾期金额的千分之一逐日支付违约金。",
    "承租方逾期返还，须按日承担五百元违约金。",
    "违反许可用途限制的一方应赔偿由此导致的直接损失。",
    "违约方在接到书面要求后12日内赔偿守约方的实际损失。",
    "迟延交付的，每延误一日应向买方支付八十元违约金。",
    "The breaching party shall compensate the other party for direct losses.",
)
RENEW = (
    "期满前30日任一方未书面提出异议，本合同自动续期一年。",
    "合同期满不自动续签。续签须另订书面协议。",
    "本协议届满后，双方协商一致方可续约。",
    "租赁期限届满后自动延长六个月。",
    "双方可在到期前四十五日协商续订许可协议。",
    "到期后不再续约。",
    "合同每次自动续约十二个月，除非任一方提前60日通知对方。",
    "This agreement automatically renews for twelve months unless cancelled.",
)
END = (
    "供货方迟延十五日仍未交货，采购人可以解除本合同。",
    "服务连续中断达到四十八小时，委托方有权立即终止协议。",
    "任一方均可提前20日发出书面通知解除合同。",
    "承租方擅自转租的，出租人有权解除租赁合同。",
    "被许可方超出许可区域使用软件，许可方可单方终止合同。",
    "保密资料泄露时，披露方有权以书面通知解除协议。",
    "双方书面协商一致可以提前终止本合同。",
    "Either party may terminate the agreement on 14 days written notice.",
)
NEGATIVE = ("双方尚未约定付款日期。", "本页不构成违约责任约定。", "续约安排仅为讨论草案。", "目录列示解除条款，正文暂缺。")


def cases():
    for idx in range(64):
        group, member = divmod(idx, 8)
        last = 2 if idx % 8 == 1 else 1
        for revision in range(1, last + 1):
            days = 9 + ((idx * 13 + revision * 7) % 47)
            number = f"MIX-{idx+1:03d}"
            fmt = "scan" if member == 6 else "docx" if member in (3, 4) else "pdf"
            title, kind = TYPES[(idx + group) % len(TYPES)]
            party_a, party_b = BUYERS[group], SUPPLIERS[member]
            if idx % 5 == 2:
                party_b, party_a = party_a, party_b
            value = 230000 + idx * 1009 + 200 * (revision - 1)
            currency = "USD" if group in (1, 4) and member in (2, 3) else "CNY"
            signed, expires = f"2026-{group+1:02}-09", f"2028-{member+2:02}-19"
            fields = dict(party_a=party_a, party_b=party_b, amount=f"{value}.00", currency=currency,
                          signed_on=signed, expires_on=expires)
            label_a, label_b = ("甲方", "乙方") if idx % 7 else ("采购方", "供应方")
            amount = (f"{value:,}.00" if idx % 2 else str(value)) + ("美元" if currency == "USD" else "元")
            cover = [title, f"合同编号：{number}", f"{label_a}：{party_a}", f"{label_b}：{party_b}",
                     f"合同总额：{amount}", f"签署日：{signed}", f"有效期至：{expires}"]
            pay = PAY[(member + group) % 8].format(n=days)
            # Keep role-specific clauses on the relevant type of contract.
            def coherent(text):
                return (text.replace("承租方", "甲方").replace("出租人", "乙方")
                        .replace("租赁合同", "合同").replace("租赁期限", "有效期限")
                        .replace("租金", "当期费用").replace("租赁", "合作")
                        .replace("返还", "返还资料").replace("擅自转租", "擅自转让合同权利")
                        .replace("许可区域使用软件", "约定用途使用交付成果").replace("被许可方", "甲方")
                        .replace("许可方", "乙方").replace("许可用途", "成果使用").replace("许可协议", "协议")
                        .replace("设备后", "成果后").replace("物资", "成果").replace("未交货", "未交付成果")
                        .replace("服务连续中断", "履约连续中断").replace("供货方", "乙方").replace("采购人", "甲方")
                        .replace("买方", "甲方").replace("服务方", "乙方").replace("委托方", "甲方"))
            facts = [coherent(text) for text in
                     (pay, BREACH[(member + 3 * group) % 8], RENEW[(member + 5 * group) % 8], END[(2 * member + group) % 8])]
            missing = (group + member // 2) % 4 if member in (0, 5) else None
            blocks = []
            for index, (topic, text) in enumerate(zip(TOPICS, facts, strict=True)):
                if index == missing:
                    blocks.append((None, NEGATIVE[index]))
                else:
                    blocks.append((topic, text))
            if member == 2:
                blocks[0] = ("payment", f"验收合格后{days}日内，甲方支付合同价款的90%。")
                blocks.append(("payment", "质保期届满后十日内，甲方应支付剩余质保金。"))
            if member in (1, 3, 7):
                blocks.append(("breach", "丢失保密载体的，接收方还应承担一千元违约金。"))
            if member == 4:
                blocks.append(("termination", "发生持续超过九十日的不可抗力，任一方可书面解除合同。"))
            blocks += [(None, "发票资料按季度归档，妥善保存五年。"), (None, "沟通记录中的金额与时间仅供参考。")]
            if fmt != "scan":
                blocks += [(None, "附件目录中付款、违约金和续约条款的示例文字仅供参考。"),
                           (None, "该记录不代表双方同意自动续期，也不构成解除通知。")]
            rotate = idx % len(blocks)
            blocks = blocks[rotate:] + blocks[:rotate]
            anchors = {t: [] for t in TOPICS}
            items = []
            for j, (topic, text) in enumerate(blocks):
                page = 1 if fmt == "scan" else j + 2 if fmt == "pdf" else None
                anchor = None
                if fmt == "docx":
                    anchor = ({"kind": "table_row", "table": 1, "row": j + 1} if member == 3
                              else {"kind": "paragraph", "paragraph": len(cover) + j + 1})
                item = {"text": text, "page": page, "anchor": anchor}
                items.append(item)
                if topic:
                    anchors[topic].append(item)
            yield {"id": f"{number}-r{revision}", "number": number, "version": revision, "current": revision == last,
                   "title": title, "kind": kind, "company": BUYERS[group], "format": fmt, "metadata": fields,
                   "cover": cover, "blocks": items, "gold": anchors, "query_set": (idx + group) % 3}


def payload():
    return (json.dumps({"version": VERSION, "questions": QUESTIONS, "cases": list(cases())},
                       sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def materialize(directory, font):
    data = payload()
    if hashlib.sha256(data).hexdigest() != GOLD:
        raise RuntimeError("Corpus differs from the frozen mixed set.")
    directory = Path(directory)
    directory.mkdir(exist_ok=False, parents=True)
    (directory / "gold.json").write_bytes(data)
    manifest = {}
    for case in cases():
        filename = case["id"] + (".docx" if case["format"] == "docx" else ".pdf")
        path = directory / filename
        blocks = [b["text"] for b in case["blocks"]]
        if case["format"] == "pdf":
            pdf(path, [case["cover"], *[[body] for body in blocks]])
        elif case["format"] == "docx":
            word = Document()
            for line in case["cover"]:
                word.add_paragraph(line)
            if case["blocks"][0]["anchor"]["kind"] == "table_row":
                table = word.add_table(rows=len(blocks), cols=1)
                for index, text in enumerate(blocks):
                    table.cell(index, 0).text = text
            else:
                for text in blocks:
                    word.add_paragraph(text)
            word.save(path)
        else:
            quality = int(case["number"][-3:]) // 8
            f = ImageFont.truetype(str(font), 36 if quality < 4 else 32)
            image = Image.new("L", (2100, 1950), color=251)
            draw = ImageDraw.Draw(image)
            for index, text in enumerate(case["cover"] + blocks):
                draw.text((90, 80 + index * 127), text, fill=26 if quality % 2 else 60, font=f)
            if quality in (2, 3, 6, 7):
                image = image.rotate(0.45, fillcolor=251, resample=Image.Resampling.BICUBIC)
            image.convert("RGB").save(path, "PDF", resolution=200, quality=87 if quality < 4 else 69)
        manifest[case["id"]] = dict(filename=filename, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2), "utf8")
    return manifest
