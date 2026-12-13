from __future__ import annotations

import math
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile
from zlib import error as ZipDataError

from docx import Document as WordDocument
from docx.exceptions import PythonDocxError
from docx.opc.exceptions import OpcError
from docx.oxml.exceptions import XmlchemyError
from docx.table import Table
from docx.text.paragraph import Paragraph
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
from lxml.etree import XMLSyntaxError
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from ..documents.document_splitter import get_heading_level, iter_docx_blocks
from ..documents.pdf_splitter import extract_pdf_pages


SOURCE_PDF_TEXT = "pdf_text"
SOURCE_PDF_OCR = "pdf_ocr"
SOURCE_DOCX = "docx"
MAX_OCR_PAGE_CHARACTERS = 30_000
_MAX_OCR_PAGES = 20
_MAX_DOCX_CHARACTERS = 300_000
_MAX_HEADING_CHARACTERS = 240
_OCR_TIMEOUT = 12
_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_TEXT_SPLITTER = RecursiveCharacterTextSplitter(
    separators=["\n\n", "\n", "。", "；", " ", ""], chunk_size=450, chunk_overlap=60,
)


class RejectedDocument(ValueError):
    """A stored document cannot be parsed or published."""


def split_contract_text(text: str) -> list[str]:
    # Avoid combining two numbered legal articles even if both fit in one chunk.
    articles = re.split(r"(?m)(?=^(?:第[零〇一二三四五六七八九十百千\d]{1,8}[条章节]|Article\s+\d+\b))", text)
    return [piece for article in articles if article.strip() for piece in _TEXT_SPLITTER.split_text(article)]


def _ocr_lines(data: dict) -> tuple[str, float | None]:
    lines: dict[tuple[int, int, int], list[str]] = {}
    scores = []
    for index, word in enumerate(data["text"]):
        word = word.strip()
        if not word:
            continue
        key = (data["block_num"][index], data["par_num"][index], data["line_num"][index])
        words = lines.setdefault(key, [])
        # Tesseract can emit adjacent Chinese characters as separate tokens.
        if words and not (_CJK.fullmatch(words[-1][-1]) and _CJK.fullmatch(word[0])):
            words.append(" ")
        words.append(word)
        score = float(data["conf"][index])
        if math.isfinite(score) and 0 <= score <= 100:
            scores.append(score)
    text = "\n".join("".join(words) for words in lines.values())
    return text, min(scores, default=None)


def _local_ocr_page(path: Path, page: int) -> tuple[str, float | None]:
    try:
        import pytesseract
        from PIL import Image

        poppler_path = os.getenv("POPPLER_PATH", "").strip()
        executable = "pdftoppm.exe" if os.name == "nt" else "pdftoppm"
        if poppler_path:
            executable = str(Path(poppler_path) / executable)
        tesseract_command = os.getenv("TESSERACT_CMD", "").strip()
        if tesseract_command:
            pytesseract.pytesseract.tesseract_cmd = tesseract_command
        with TemporaryDirectory(prefix="contract-ocr-") as directory:
            image_path = Path(directory) / "page"
            subprocess.run(
                [executable, "-f", str(page), "-l", str(page), "-singlefile",
                 "-scale-to", "2400", "-gray", str(path), str(image_path)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=_OCR_TIMEOUT,
            )
            with Image.open(image_path.with_suffix(".pgm")) as image:
                data = pytesseract.image_to_data(
                    image, lang=os.getenv("PDF_OCR_LANGUAGE", "chi_sim+eng"),
                    output_type=pytesseract.Output.DICT, timeout=_OCR_TIMEOUT,
                )
            return _ocr_lines(data)
    except (ImportError, OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
        raise RejectedDocument(f"PDF 第 {page} 页 OCR 失败，请检查本地 OCR 服务或重新上传原件。") from exc


def parse_contract_pdf(
    path: Path, *, ocr_enabled: bool | None = None,
    ocr_page: Callable[[Path, int], tuple[str, float | None]] = _local_ocr_page,
) -> list[Document]:
    if ocr_enabled is None:
        ocr_enabled = os.getenv("CONTRACT_OCR_ENABLED", "").strip().casefold() in {"true", "1", "yes", "on"}
    ocr_pages: dict[int, tuple[str, float | None]] = {}

    def read_ocr_page(pdf_path: Path, number: int) -> str:
        if not ocr_enabled:
            raise RejectedDocument("该文件包含需要 OCR 的页面，请上传文本型 PDF 或启用合同 OCR。")
        if len(ocr_pages) >= _MAX_OCR_PAGES:
            raise RejectedDocument(f"需要 OCR 的页面不能超过 {_MAX_OCR_PAGES} 页。")
        text, confidence = ocr_page(pdf_path, number)
        if len(text) > MAX_OCR_PAGE_CHARACTERS:
            raise RejectedDocument(f"PDF 第 {number} 页 OCR 文本超过限制。")
        ocr_pages[number] = (text, confidence)
        return text

    try:
        reader = PdfReader(path)
        if reader.is_encrypted or len(reader.pages) > 300:
            raise RejectedDocument("请上传未加密且不超过 300 页的 PDF。")
        pages = extract_pdf_pages(path, ocr_page=read_ocr_page)
    except PyPdfError as exc:
        raise RejectedDocument("PDF 无法解析。") from exc
    documents = []
    for page in pages:
        if page.number in ocr_pages:
            text, confidence = ocr_pages[page.number]
            documents.append(Document(page_content=text, metadata={
                "page": page.number, "source_kind": SOURCE_PDF_OCR, "ocr_confidence": confidence,
            }))
            continue
        for part in split_contract_text(page.text):
            documents.append(Document(page_content=part, metadata={"page": page.number}))
        for table_no, table in enumerate(page.tables, 1):
            for row_no, row in enumerate(table, 1):
                anchor = {"kind": "pdf_table", "table": table_no, "row": row_no}
                for part in split_contract_text(row):
                    documents.append(Document(page_content=part, metadata={
                        "page": page.number, "source_anchor": anchor,
                    }))
    if not documents:
        raise RejectedDocument("PDF 未提取到可检索的正文。")
    return documents


def _docx_row_text(row) -> str:
    cell_texts = []
    seen = set()
    for cell in row.cells:
        if cell._tc in seen:
            continue
        seen.add(cell._tc)
        pieces = []
        for block in cell.iter_inner_content():
            if isinstance(block, Paragraph):
                pieces.append(block.text.strip())
            else:
                pieces.extend(_docx_row_text(nested) for nested in block.rows)
        cell_texts.append("\n".join(piece for piece in pieces if piece))
    return " | ".join(cell_texts) if any(cell_texts) else ""


def parse_contract_docx(path: Path) -> list[Document]:
    documents = []
    size = 0
    paragraph_number = table_number = 0
    headings: list[tuple[int, str]] = []

    def add_block(text: str, anchor: dict) -> None:
        nonlocal size
        size += len(text)
        if size > _MAX_DOCX_CHARACTERS:
            raise RejectedDocument("DOCX 正文文本超过限制。")
        anchor["section"] = [heading for _, heading in headings]
        documents.extend(
            Document(page_content=piece, metadata={"source_kind": SOURCE_DOCX, "source_anchor": anchor})
            for piece in split_contract_text(text)
        )

    try:
        document = WordDocument(str(path))
        for block in iter_docx_blocks(document):
            if isinstance(block, Paragraph):
                paragraph_number += 1
                text = block.text.strip()
                level = get_heading_level(block)
                if level is not None and 1 <= level <= 9:
                    while headings and headings[-1][0] >= level:
                        headings.pop()
                    headings.append((level, text[:_MAX_HEADING_CHARACTERS]))
                add_block(text, {"kind": "paragraph", "paragraph": paragraph_number})
            elif isinstance(block, Table):
                table_number += 1
                for row_number, row in enumerate(block.rows, 1):
                    add_block(_docx_row_text(row), {"kind": "table_row", "table": table_number, "row": row_number})
    except RejectedDocument:
        raise
    except (BadZipFile, KeyError, OpcError, PythonDocxError, RuntimeError, ValueError,
            XMLSyntaxError, XmlchemyError, ZipDataError) as exc:
        raise RejectedDocument("DOCX 无法解析。") from exc
    if not documents:
        raise RejectedDocument("DOCX 未提取到可检索的正文。")
    return documents
