"""按页读取 PDF 文字、表格和版面，扫描页交由 OCR 处理。"""
from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import TypedDict

from pypdf import PdfReader

from .document_cleaning import (
    clean_table,
    clean_text,
)

OcrPage = Callable[[Path, int], str]


class PdfOcrUnavailableError(RuntimeError):
    """PDF needs OCR but the local OCR runtime is unavailable."""


@dataclass
class ExtractedPage:
    number: int
    text: str
    parser: str
    tables: list[list[str]] = field(default_factory=list)
    cleaning_traces: list[dict] = field(default_factory=list)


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
