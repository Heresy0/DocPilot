"""保留 PDF 原有的文字、表格清洗规则及内容指纹。"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata

CLEANING_VERSION = "conservative-v2"


def _digest(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def cleaning_trace(before, after, *, profile, rules=(), scope=None, counts=None):
    """Hashes refer to extracted text/structure, never to an entire source file."""
    record = {"version": CLEANING_VERSION, "profile": profile, "scope": scope or {},
                  "input_sha256": _digest(before), "output_sha256": _digest(after),
                  "changed": before != after, "applied_rules": list(rules), "counts": counts or {}}
    return {"id": _digest(record), **record}


def clean_text(text: str, *, profile: str, scope=None):
    original, rules = text, []
    def apply(name, value):
        nonlocal text
        if value != text:
            rules.append(name)
            text = value
    if profile == 'pdf_text':
        apply('unicode_nfkc', unicodedata.normalize('NFKC', text))
        apply('remove_nul', text.replace('\x00', ''))
        apply('remove_soft_hyphen', text.replace('\u00ad', ''))
        apply('join_english_hyphenation', re.sub(r'(?<=[A-Za-z])-\s*\n\s*(?=[A-Za-z])', '', text))
        apply('normalize_crlf', text.replace('\r\n', '\n'))
        apply('normalize_horizontal_space', '\n'.join(re.sub(r'[\t \u3000]+', ' ', line).strip() for line in text.split('\n')))
        apply('strip_edges', text.strip())
    elif profile == 'text_file':
        apply('remove_utf8_bom', text.removeprefix('\ufeff'))
        apply('normalize_newlines', text.replace('\r\n', '\n').replace('\r', '\n'))
        apply('remove_nul', text.replace('\x00', ''))
    elif profile == 'table_cell':
        apply('normalize_cell_whitespace', re.sub(r'\s+', ' ', text).strip())
    elif profile == 'prose':
        apply('strip_edges', text.strip())
    elif profile != 'literal':
        raise ValueError('Unknown cleaning profile')
    return text, cleaning_trace(original, text, profile=profile, rules=rules, scope=scope)


def clean_table(cells, *, scope=None):
    """Keep cell positions and empty cells; retain the existing blank-row rule."""
    rows, normalized, changed_cells, empty_cells, dropped_rows = [], [], 0, 0, 0
    for row in cells:
        values = []
        for cell in row:
            empty_cells += cell is None
            text, trace = clean_text(cell or '', profile='table_cell')
            changed_cells += int(trace['changed'])
            values.append(text)
        if any(values):
            rows.append('|'.join(values))
            normalized.append(values)
        else:
            dropped_rows += 1
    rules = []
    if changed_cells:
        rules.append('normalize_cell_whitespace')
    if empty_cells:
        rules.append('normalize_empty_cells')
    if dropped_rows:
        rules.append('drop_empty_table_rows')
    return rows, cleaning_trace(cells, normalized, profile='table_cells', scope=scope,
        rules=rules, counts={"changed_cells": changed_cells, "normalized_empty_cells": empty_cells,
                                "dropped_empty_rows": dropped_rows})
