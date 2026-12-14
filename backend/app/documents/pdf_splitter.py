# PDF 从逐页提取到按版面分块。输出保留页码、章节以及文本和表格的来源信息，便于预览和复核。
from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import TypedDict

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader

from .chunk_quality import annotate_chunks, classify_chunk
from .document_cleaning import (
    clean_document,
    clean_table,
    clean_text,
    cleaning_trace,
    remove_repeated_marginalia,
)
from .document_splitter import (
    document_type_from_name,
    is_rule_introduction,
    split_large_table,
    split_rule_text,
)
from .ocr_review import apply_reviewed_ocr

OcrPage = Callable[[Path, int], str]

_HEADING_PATTERN = re.compile(
    r"^(?:"
    r"第[一二三四五六七八九十百千万0-9]+[章节篇部]|"
    r"[0-9]+(?:\.[0-9]+){0,3}[、.\s]+"
    r")\S+"
)
_LIST_PATTERN = re.compile(
    r"^(?:[-•·]|\(?[0-9一二三四五六七八九十]+(?:[、)）]|\.(?!\d)))"
)
_TERMINAL_PUNCTUATION = tuple("。！？!?；;：:")
_HEADING_MARKER_PATTERN = re.compile(
    r"^\[\[PDF_HEADING_(\d+)]](.*)$"
)


class PdfOcrUnavailableError(RuntimeError):
    """PDF needs OCR but the local OCR runtime is unavailable."""


class PdfTextExtractionError(ValueError):
    """An image page needed OCR but produced no text; review before indexing."""

    def __init__(self, page_numbers: list[int]):
        self.page_numbers = page_numbers
        super().__init__(
            f"PDF 第 {', '.join(map(str, page_numbers))} 页 OCR 未提取到文字；"
            "无法确认是否为空白页，请复核后再入库。"
        )


# 保存单页抽取结果，用于后续 OCR 修订、页眉页脚去重和结构识别。
@dataclass
class ExtractedPage:
    number: int
    text: str
    parser: str
    tables: list[list[str]] = field(default_factory=list)
    cleaning_traces: list[dict] = field(default_factory=list)


# 保存识别后的段落、列表或表格及其页码跨度，供分块时构造引用定位。
@dataclass
class PdfUnit:
    kind: str
    content: str | list[str]
    section_path: tuple[str, ...]
    page_start: int
    page_end: int
    parsers: tuple[str, ...]
    rule_intro: str = ""
    metadata: dict = field(default_factory=dict)


def split_pdf(
    file_path: str | Path,
    *,
    document_name: str | None = None,
    ocr_page: OcrPage | None = None,
) -> list[Document]:
    """Split a PDF while retaining page, section, and layout context."""
    path = Path(file_path).resolve()
    resolved_document_name = document_name or path.stem
    pages = extract_pdf_pages(path, ocr_page=ocr_page)
    empty_ocr_pages = [page.number for page in pages
                       if page.parser == "ocr" and not page.text.strip() and not page.tables]
    if empty_ocr_pages:
        raise PdfTextExtractionError(empty_ocr_pages)
    corrections = {}
    if any(page.parser == 'ocr' for page in pages):
        file_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        for page in pages:
            if page.parser == 'ocr':
                before = page.text
                page.text, corrections[page.number] = apply_reviewed_ocr(page.text, file_hash=file_hash, page=page.number)
                if corrections[page.number]:
                    page.cleaning_traces.append(cleaning_trace(before, page.text, profile="reviewed_ocr",
                        rules=["hash_bound_reviewed_ocr"], scope={"format":"pdf", "page":page.number},
                        counts={"corrections":len(corrections[page.number])}))
    pages = remove_repeated_marginalia(pages, document_name=resolved_document_name)
    units = clean_document(collect_pdf_units(pages), source_format="pdf",
        upstream_traces=[trace for page in pages for trace in page.cleaning_traces])

    normal_splitter = RecursiveCharacterTextSplitter(
        separators=[
            "\n\n",
            "\n",
            "。",
            "！",
            "？",
            "?",
            "；",
            "，",
            " ",
            "",
        ],
        chunk_size=450,
        chunk_overlap=60,
    )
    chunks: list[Document] = []
    document_type = document_type_from_name(
        resolved_document_name
    )

    for unit_index, unit in enumerate(units):
        section_path = " > ".join(unit.section_path)
        section_name = section_path or "文档说明"
        page_label = (
            str(unit.page_start)
            if unit.page_start == unit.page_end
            else f"{unit.page_start}-{unit.page_end}"
        )
        prefix = (
            f"文档：{resolved_document_name}\n"
            f"章节：{section_name}\n"
            f"页码：{page_label}\n"
        )

        if unit.kind == "table":
            parts = split_large_table(
                list(unit.content),
                max_chars=900,
            )
        else:
            parts = split_rule_text(str(unit.content), normal_splitter, rule_intro=unit.rule_intro)

        parent_key = (
            f"pdf:{section_name}:{unit.page_start}:"
            f"{unit.page_end}:{unit_index}"
        )
        parser = "+".join(sorted(set(unit.parsers)))

        for part_index, part in enumerate(parts):
            if not part.strip():
                continue
            chunks.append(
                Document(
                    page_content=f"{prefix}\n{part.strip()}",
                    metadata={
                        "source": str(path),
                        "document_name": resolved_document_name,
                        "document_type": document_type,
                        "section_path": section_path,
                        "chunk_type": unit.kind,
                        "parent_key": parent_key,
                        "chunk_in_parent": part_index,
                        "page_start": unit.page_start,
                        "page_end": unit.page_end,
                        "parser": parser,
                        **unit.metadata,
                        **({"rule_intro": unit.rule_intro} if unit.rule_intro else {}),
                    },
                )
            )

    for chunk in chunks:
        applied = [fix for number, fixes in corrections.items()
                   if chunk.metadata['page_start'] <= number <= chunk.metadata['page_end']
                   for fix in fixes if fix['after'] in chunk.page_content]
        if applied:
            chunk.metadata['ocr_corrections'] = applied
    # 人名修订只覆盖该字段，其他 OCR 字段仍需各自复核。
    return annotate_chunks(chunks)


def extract_pdf_pages(
    file_path: str | Path,
    *,
    ocr_page: OcrPage | None = None,
) -> list[ExtractedPage]:
    path = Path(file_path).resolve()
    reader = PdfReader(str(path))
    layout_pages = _extract_layout_pages(path)
    extracted: list[ExtractedPage] = []

    for page_index, page in enumerate(reader.pages):
        page_number = page_index + 1
        # 优先使用版面解析保留表格和多栏阅读顺序，逐页回退到原生文本层。
        layout_page = layout_pages.get(page_number)
        text = (
            layout_page.text
            if layout_page is not None
            else (page.extract_text() or "")
        )
        tables = (
            layout_page.tables
            if layout_page is not None
            else []
        )
        parser = (
            layout_page.parser
            if layout_page is not None
            else "pypdf"
        )

        if (
            _meaningful_character_count(text)
            < _ocr_min_characters()
            and _page_has_images(page)
        ):
            text = _run_ocr(
                path,
                page_number,
                ocr_page=ocr_page,
            )
            parser = "ocr"

        text, trace = clean_text(text, profile="pdf_text", scope={"format":"pdf", "page":page_number})
        # 保留 OCR 失败记录，防止只提取部分内容的 PDF 悄悄进入发布流程。
        # 没有图像且确实为空白的原生页面可跳过 OCR。
        if text or tables or parser == "ocr":
            extracted.append(
                ExtractedPage(
                    number=page_number,
                    text=text,
                    parser=parser,
                    tables=tables,
                    cleaning_traces=[*(layout_page.cleaning_traces if layout_page else []), trace],
                )
            )

    return extracted


def normalize_pdf_text(text: str) -> str:
    """Compatibility wrapper for the shared PDF text-cleaning policy."""
    return clean_text(text, profile="pdf_text")[0]


def collect_pdf_units(
    pages: list[ExtractedPage],
) -> list[PdfUnit]:
    units: list[PdfUnit] = []
    headings: list[str] = []
    paragraph_lines: list[str] = []
    paragraph_start = 0
    paragraph_end = 0
    paragraph_parsers: set[str] = set()

    def flush_paragraph() -> None:
        nonlocal paragraph_lines
        if not paragraph_lines:
            return
        units.append(
            PdfUnit(
                kind="paragraph",
                content=_join_wrapped_lines(paragraph_lines),
                section_path=tuple(headings),
                page_start=paragraph_start,
                page_end=paragraph_end,
                parsers=tuple(sorted(paragraph_parsers)),
            )
        )
        paragraph_lines = []
        paragraph_parsers.clear()

    for page in pages:
        lines = page.text.splitlines()
        for line in lines:
            line = line.strip()
            if not line:
                flush_paragraph()
                continue

            heading_level = _heading_level(line)
            line = _strip_heading_marker(line)
            if heading_level is not None:
                flush_paragraph()
                headings = headings[: heading_level - 1]
                headings.append(line)
                continue

            if _LIST_PATTERN.match(line):
                flush_paragraph()
                units.append(
                    PdfUnit(
                        kind="list",
                        content=line,
                        section_path=tuple(headings),
                        page_start=page.number,
                        page_end=page.number,
                        parsers=(page.parser,),
                    )
                )
                continue

            # 列表项换行后仍属于同一条目。
            # 跨页时也保留末尾文字在原条目里，避免误拆成新段落。
            previous = units[-1] if units else None
            if (not paragraph_lines and previous and previous.kind == "list"
                    and previous.section_path == tuple(headings)
                    and not str(previous.content).endswith(_TERMINAL_PUNCTUATION)):
                previous.content = _join_wrapped_lines([str(previous.content), line])
                previous.page_end = page.number
                previous.parsers = tuple(sorted(set(previous.parsers + (page.parser,))))
                continue

            if not paragraph_lines:
                paragraph_start = page.number
            paragraph_end = page.number
            paragraph_parsers.add(page.parser)
            paragraph_lines.append(line)

            if line.endswith(_TERMINAL_PUNCTUATION):
                flush_paragraph()

        for table in page.tables:
            flush_paragraph()
            if table:
                units.append(
                    PdfUnit(
                        kind="table",
                        content=table,
                        section_path=tuple(headings),
                        page_start=page.number,
                        page_end=page.number,
                        parsers=(page.parser,),
                    )
                )

    flush_paragraph()
    return _coalesce_units(_bind_pdf_rule_lists(units))


def _bind_pdf_rule_lists(units: list[PdfUnit]) -> list[PdfUnit]:
    results: list[PdfUnit] = []
    for unit in units:
        previous = results[-1] if results else None
        if (previous and unit.kind == "list" and previous.section_path == unit.section_path
                and (previous.kind == "rule_group" or (
                    previous.kind == "paragraph" and is_rule_introduction(str(previous.content))))):
            results[-1] = PdfUnit(
                "rule_group", f"{previous.content}\n{unit.content}", previous.section_path,
                previous.page_start, unit.page_end,
                tuple(sorted(set(previous.parsers + unit.parsers))),
                previous.rule_intro or str(previous.content),
            )
        else:
            results.append(unit)
    return results


def _coalesce_units(units: Iterable[PdfUnit]) -> list[PdfUnit]:
    results: list[PdfUnit] = []
    for unit in units:
        if not results or unit.kind in {"table", "rule_group"}:
            results.append(unit)
            continue

        previous = results[-1]
        if (
            previous.kind != unit.kind
            or previous.kind == "rule_group"
            or previous.section_path != unit.section_path
            or classify_chunk(str(previous.content), {"section_path": " > ".join(previous.section_path)})
            != classify_chunk(str(unit.content), {"section_path": " > ".join(unit.section_path)})
            or len(str(previous.content)) + len(str(unit.content)) > 1800
        ):
            results.append(unit)
            continue

        results[-1] = PdfUnit(
            kind=previous.kind,
            content=(
                f"{previous.content}\n{unit.content}"
            ),
            section_path=previous.section_path,
            page_start=previous.page_start,
            page_end=unit.page_end,
            parsers=tuple(
                sorted(set(previous.parsers + unit.parsers))
            ),
            rule_intro=previous.rule_intro,
        )
    return results


def _extract_layout_pages(path: Path) -> dict[int, ExtractedPage]:
    if not _env_enabled("PDF_LAYOUT_ENABLED", default=True):
        return {}
    try:
        import pdfplumber
    except ImportError:
        return {}

    pages: dict[int, ExtractedPage] = {}
    try:
        with pdfplumber.open(str(path)) as pdf:
            for page_number, page in enumerate(pdf.pages, start=1):
                tables: list[list[str]] = []
                table_boxes: list[
                    tuple[float, float, float, float]
                ] = []
                try:
                    found_tables = page.find_tables()
                except Exception:  # noqa: BLE001 - 表格解析是可选步骤，失败时继续提取正文。
                    found_tables = []

                table_traces = []
                for table_index, table in enumerate(found_tables):
                    rows, table_trace = clean_table(table.extract(),
                        scope={"format":"pdf", "page":page_number, "table":table_index})
                    if len(rows) >= 2:
                        tables.append(rows)
                        table_traces.append(table_trace)
                        table_boxes.append(table.bbox)

                text_page = page
                if table_boxes:
                    text_page = page.filter(
                        lambda obj, boxes=table_boxes: not any(
                            _object_inside_box(obj, box)
                            for box in boxes
                        )
                    )

                text = _extract_reading_order_text(text_page)
                pages[page_number] = ExtractedPage(
                    number=page_number,
                    text=text,
                    parser=(
                        "pdfplumber-layout"
                        if tables or _looks_multicolumn(text_page)
                        else "pdfplumber"
                    ),
                    tables=tables,
                    cleaning_traces=table_traces,
                )
    except Exception:  # noqa: BLE001 - 异常版面回退到基础提取。
        # 版面解析用于补充结构。遇到异常版面数据时，
        # 仍可回退到 pypdf 的基础文本提取。
        return {}
    return pages


def _extract_reading_order_text(page) -> str:
    try:
        words = page.extract_words(
            use_text_flow=False,
            keep_blank_chars=False,
            extra_attrs=["size"],
        )
    except Exception:  # noqa: BLE001 - 分栏失败保留整页正文。
        return page.extract_text() or ""
    if not words:
        return ""

    sizes = [
        float(word["size"])
        for word in words
        if word.get("size") is not None
    ]
    body_size = median(sizes) if sizes else 0.0
    columns = _split_word_columns(words, float(page.width))
    rendered: list[str] = []
    for column in columns:
        lines: list[list[dict]] = []
        for word in sorted(column, key=lambda item: (item["top"], item["x0"])):
            if not lines or not _same_text_line(lines[-1], word):
                lines.append([word])
            else:
                lines[-1].append(word)
        for line in lines:
            text = " ".join(
                str(word["text"])
                for word in sorted(line, key=lambda item: item["x0"])
            )
            line_size = max(
                (
                    float(word.get("size") or 0)
                    for word in line
                ),
                default=0.0,
            )
            if (
                body_size > 0
                and line_size >= body_size * 1.25
                and len(text) <= 60
            ):
                text = f"[[PDF_HEADING_1]]{text}"
            rendered.append(text)
    return "\n".join(rendered)


def _same_text_line(line: list[dict], word: dict) -> bool:
    # 上标和下标的顶部位置不同，但在垂直方向上可能与正文字符重叠。
    # 以最高的字符为对齐基准，避免小符号把下一行误归到本行。
    anchor = max(line, key=lambda item: item["bottom"] - item["top"])
    overlap = min(anchor["bottom"], word["bottom"]) - max(anchor["top"], word["top"])
    height = min(anchor["bottom"] - anchor["top"], word["bottom"] - word["top"])
    return overlap > 0 and overlap >= height * 0.5


def _split_word_columns(
    words: list[dict],
    page_width: float,
) -> list[list[dict]]:
    centers = sorted(
        (float(word["x0"]) + float(word["x1"])) / 2
        for word in words
    )
    if len(centers) < 4:
        return [words]
    gaps = [
        (right - left, (right + left) / 2)
        for left, right in pairwise(centers)
    ]
    largest_gap, divider = max(gaps)
    if largest_gap < page_width * 0.12:
        return [words]
    # 词中心的距离不能用来判断分栏间隙。
    # 中文提取器可能把通栏长句和旁边的短句各识别成一个词。
    left = [
        word
        for word in words
        if (
            float(word["x0"]) + float(word["x1"])
        ) / 2 < divider
    ]
    right = [word for word in words if word not in left]
    if len(left) < 2 or len(right) < 2:
        return [words]
    if max(float(word["x1"]) for word in left) >= min(float(word["x0"]) for word in right):
        return [words]
    left_lines = {
        round(float(word["top"]) / 4)
        for word in left
    }
    right_lines = {
        round(float(word["top"]) / 4)
        for word in right
    }
    if len(left_lines & right_lines) < 2:
        return [words]
    return [left, right]


def _looks_multicolumn(page) -> bool:
    try:
        words = page.extract_words()
    except Exception:  # noqa: BLE001 - 可选的分栏检测失败时使用普通布局。
        return False
    return len(_split_word_columns(words, float(page.width))) > 1


def _object_inside_box(
    obj: dict,
    box: tuple[float, float, float, float],
) -> bool:
    x0, top, x1, bottom = box
    center_x = (float(obj.get("x0", 0)) + float(obj.get("x1", 0))) / 2
    center_y = (float(obj.get("top", 0)) + float(obj.get("bottom", 0))) / 2
    return x0 <= center_x <= x1 and top <= center_y <= bottom


class _PopplerOptions(TypedDict, total=False):
    poppler_path: str


def _run_ocr(
    path: Path,
    page_number: int,
    *,
    ocr_page: OcrPage | None,
) -> str:
    if ocr_page is not None:
        return ocr_page(path, page_number)
    if not _env_enabled("PDF_OCR_ENABLED", default=True):
        return ""

    try:
        import pytesseract
        from pdf2image import convert_from_path
    except ImportError as exc:
        raise PdfOcrUnavailableError(
            "PDF 页面没有可提取文本，需要 OCR；请安装 "
            "pytesseract、pdf2image、Poppler 和 Tesseract。"
        ) from exc

    tesseract_command = os.getenv("TESSERACT_CMD", "").strip()
    if tesseract_command:
        pytesseract.pytesseract.tesseract_cmd = tesseract_command
    poppler_path = os.getenv("POPPLER_PATH", "").strip() or None
    raw_dpi = os.getenv("PDF_OCR_DPI", "220")
    try:
        dpi = int(raw_dpi)
    except ValueError as exc:
        raise ValueError("PDF_OCR_DPI 必须为150到400之间的整数") from exc
    if not 150 <= dpi <= 400:
        raise ValueError("PDF_OCR_DPI 必须为150到400之间的整数")

    options: _PopplerOptions = {"poppler_path": poppler_path} if poppler_path else {}
    try:
        images = convert_from_path(
            str(path),
            dpi=dpi,
            first_page=page_number,
            last_page=page_number,
            **options,
            fmt="png",
            thread_count=1,
        )
        if not images:
            return ""
        text = pytesseract.image_to_string(
            images[0],
            lang=os.getenv("PDF_OCR_LANGUAGE", "chi_sim+eng"),
        )
        # 显式启用的离线候选路径，仅对空结果重试一次。
        # 此处不对非空结果或 OCR 复核标记作认证。
        if not text.strip() and _env_enabled("PDF_OCR_RETRY_EMPTY", default=False):
            text = pytesseract.image_to_string(
                images[0], lang=os.getenv("PDF_OCR_LANGUAGE", "chi_sim+eng"),
                config="--psm 6",
            )
        return text
    except Exception as exc:
        raise PdfOcrUnavailableError(
            f"PDF 第 {page_number} 页 OCR 失败：{exc}"
        ) from exc


def _heading_level(line: str) -> int | None:
    marker_match = _HEADING_MARKER_PATTERN.match(line)
    marker_level: int | None = None
    if marker_match is not None:
        marker_level = max(1, int(marker_match.group(1)))
        line = marker_match.group(2).strip()
    if len(line) > 60:
        return None
    # 普通正文自动换行后，首行通常没有句末标点。
    # 逗号或完整句后的续文提示这里是正文，
    # 即使字号变化使版面解析初步标成标题。
    if re.search(r"[，,；;]|[。！？!?].+", line):
        return None
    # 以数字开头的正文可能在写次数（如“3 次，……”），也可能是列表。
    # 没有点号或列表标记时，也要保留完整句子的原有归类。
    # 明确的版式标记仍优先于这项文本判断。
    if marker_level is None and line.endswith(("。", "；", ";", "！", "!", "？", "?")):
        return None
    if not _HEADING_PATTERN.match(line):
        return marker_level
    if line.startswith("第"):
        return 1
    match = re.match(r"^(\d+(?:\.\d+)*)", line)
    if match is None:
        return 1
    return match.group(1).count(".") + 1


def _strip_heading_marker(line: str) -> str:
    match = _HEADING_MARKER_PATTERN.match(line)
    if match is None:
        return line
    return match.group(2).strip()


def _join_wrapped_lines(lines: list[str]) -> str:
    result = ""
    for line in lines:
        if not result:
            result = line
            continue
        separator = " " if result[-1:].isascii() and line[:1].isascii() else ""
        result = f"{result}{separator}{line}"
    return result


def _meaningful_character_count(text: str) -> int:
    return len(re.sub(r"\W+", "", text, flags=re.UNICODE))


def _ocr_min_characters() -> int:
    raw_value = os.getenv("PDF_OCR_MIN_CHARACTERS", "20")
    try:
        return max(0, int(raw_value))
    except ValueError:
        return 20


def _page_has_images(page) -> bool:
    try:
        return bool(page.images)
    except Exception:  # noqa: BLE001 - 异常资源字典使用页面原始资源。
        resources = page.get("/Resources") or {}
        return bool(resources.get("/XObject"))


def _env_enabled(name: str, *, default: bool) -> bool:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    return raw_value.strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
