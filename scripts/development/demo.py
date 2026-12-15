"""Generate synthetic contract PDFs and a portable benchmark manifest."""

import argparse
import json
from pathlib import Path

from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

CASES = (
    ("HT-001", 1, "采购设备合同", "procurement", "明川科技有限公司", "星谷设备有限公司", "500000.00", "2027-06-30", "甲方应在收到乙方发票后30日内完成付款。"),
    ("HT-001", 2, "采购设备合同", "procurement", "明川科技有限公司", "星谷设备有限公司", "500000.00", "2027-06-30", "甲方应在收到乙方发票后45日内完成付款。"),
    ("HT-002", 1, "采购材料合同", "procurement", "明川科技有限公司", "青禾材料有限公司", "540000.00", "2027-07-31", "甲方应在货物验收后15日内完成付款。"),
    ("HT-003", 1, "技术支持服务合同", "service", "明川科技有限公司", "云岭服务有限公司", "120000.00", "2027-12-31", "双方未另行约定付款期限。"),
    ("HT-004", 1, "维护服务合同", "service", "清源技术有限公司", "云岭服务有限公司", "80000.00", "2027-09-30", "甲方应在每月收到结算单后10日内支付服务费。"),
    ("HT-005", 1, "办公用品采购合同", "procurement", "清源技术有限公司", "星谷设备有限公司", "25000.00", "2027-04-30", "甲方应在签收货物后7日内完成付款。"),
)


def pdf(path: Path, pages: list[list[str]], *, browser_preview: bool = False) -> None:
    writer = PdfWriter()
    name = NameObject
    font = DictionaryObject({
        name("/Type"): name("/Font"), name("/Subtype"): name("/Type0"),
        name("/BaseFont"): name("/STSong-Light"), name("/Encoding"): name("/UniGB-UCS2-H"),
        name("/DescendantFonts"): ArrayObject([DictionaryObject({
            name("/Type"): name("/Font"), name("/Subtype"): name("/CIDFontType0"),
            name("/BaseFont"): name("/STSong-Light"), name("/DW"): NumberObject(1000),
            name("/CIDSystemInfo"): DictionaryObject({name("/Registry"): TextStringObject("Adobe"),
                                                       name("/Ordering"): TextStringObject("GB1"),
                                                       name("/Supplement"): NumberObject(4)}),
        })]),
    })
    for lines in pages:
        page = writer.add_blank_page(595, 842)
        page[name("/Resources")] = DictionaryObject({name("/Font"): DictionaryObject({name("/F1"): font})})
        content = DecodedStreamObject()
        commands = ["BT /F1 13 Tf 52 780 Td 24 TL"]
        commands.extend(f"<{line.encode('utf-16-be').hex()}> Tj T*" for line in lines)
        content.set_data(("\n".join(commands) + "\nET\n").encode("ascii"))
        if browser_preview:
            # PDF viewers need an indirect content stream to paint the page.
            page.replace_contents(content.flate_encode())
        else:
            # Benchmark corpora freeze the original PDF bytes in their manifests.
            page[name("/Contents")] = content
    writer.write(path)


def generate(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    manifest = []
    for number, version, title, kind, party_a, party_b, amount, expiry, clause in CASES:
        filename = f"{number}-V{version}.pdf"
        pdf(output / filename, [[title, f"合同编号：{number}", f"甲方：{party_a}", f"乙方：{party_b}",
                                 f"合同金额：{amount}元", "签署日期：2026-12-01", f"到期日期：{expiry}"],
                                ["付款安排", clause, "双方应保存有关签收凭证。"]], browser_preview=True)
        manifest.append({"filename": filename, "number": number, "version": version, "title": title, "kind": kind,
                         "fields": {"party_a": party_a, "party_b": party_b, "amount": amount, "currency": "CNY",
                                    "signed_on": "2026-12-01", "expires_on": expiry},
                         "expected_evidence": None if "未另行" in clause else {"page": 2, "text": clause}})
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    generate(parser.parse_args().output)
