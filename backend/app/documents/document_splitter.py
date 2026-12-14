"""按原件中的顺序遍历 DOCX 段落、表格并识别标题层级。"""
from __future__ import annotations

import re
from collections.abc import Iterator

from docx.document import Document as WordDocumentType
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph

NUMBERED_HEADING_PATTERN = re.compile(
    r"^(\d+(?:\.\d+)*)\s+\S"
)


def iter_docx_blocks(
        document: WordDocumentType,
) -> Iterator[Paragraph | Table]:
    """按照Word中的真实顺序遍历段落和表格。"""
    for child in document.element.body.iterchildren():
        if isinstance(child,CT_P):
            yield Paragraph(child,document)
        elif isinstance(child,CT_Tbl):
            yield Table(child,document)


def get_heading_level(paragraph: Paragraph) -> int | None:
    text = paragraph.text.strip()
    if not text:
        return None

    style = paragraph.style
    style_name = (style.name or "") if style is not None else ""

    match = re.search(
        r"(?:Heading|标题)\s*(\d+)",
        style_name,
        flags=re.IGNORECASE,
    )
    if match:
        return int(match.group(1))

    #兼容“1 数据分级”“3.1 紧急变更”一类标题
    match = NUMBERED_HEADING_PATTERN.match(text)

    if match and len(text) <= 50:
        return match.group(1).count(".") + 1

    return None
