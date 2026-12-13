import hashlib
import os
import re
import time
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4
from zipfile import BadZipFile, ZipFile
from zlib import error as ZipDataError

from lxml import etree
from sqlalchemy import select

from .models import ContractVersion


OBJECT_KEY = re.compile(r"[a-f0-9]{32}\.(?:pdf|docx)")
_DOCUMENT_HEADERS = {"pdf": b"%PDF-", "docx": b"PK\x03\x04"}
_DOCX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
_DOCX_MAIN_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
_OPC_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_OPC_RELATIONSHIPS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_MACRO_MARKERS = ("macroenabled", "vbaproject", "vbadata")
_MAX_DOCX_UNPACKED = 96 * 1024 * 1024
_MAX_DOCX_MEMBERS = 4096
_MAX_DOCX_MANIFEST = 1024 * 1024


class InvalidContractFile(ValueError):
    pass


def store_pdf(root: Path, stream: BinaryIO, max_bytes: int) -> tuple[str, str, int]:
    return store_original(root, stream, max_bytes, file_format="pdf")


def _docx_manifest(package: ZipFile, name: str, root_tag: str):
    member = package.getinfo(name)
    if member.file_size > _MAX_DOCX_MANIFEST:
        raise InvalidContractFile("DOCX 类型清单超过限制。")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    content = etree.fromstring(package.read(member), parser)
    if content.getroottree().docinfo.doctype or content.tag != root_tag:
        raise InvalidContractFile("DOCX 类型清单无效。")
    return content


def _validate_docx(path: Path) -> None:
    try:
        with ZipFile(path) as package:
            members = package.infolist()
            names = {member.filename for member in members}
            if len(members) > _MAX_DOCX_MEMBERS or sum(member.file_size for member in members) > _MAX_DOCX_UNPACKED:
                raise InvalidContractFile("DOCX 解压后的内容超过限制。")
            if len({name.casefold() for name in names}) != len(members) or any(
                name.startswith("/") or "\\" in name or ":" in name or ".." in name.split("/")
                for name in names
            ):
                raise InvalidContractFile("DOCX 内部文件路径无效。")
            if any(member.flag_bits & 1 for member in members):
                raise InvalidContractFile("请上传未加密的 DOCX 文件。")
            if any(name.casefold().endswith(("vbaproject.bin", "vbadata.xml")) for name in names):
                raise InvalidContractFile("请上传不含宏的 DOCX 文件。")
            content = _docx_manifest(package, "[Content_Types].xml", f"{_OPC_TYPES}Types")
            relations = _docx_manifest(package, "_rels/.rels", f"{_OPC_RELATIONSHIPS}Relationships")
            main_parts = [
                part.get("PartName", "").removeprefix("/") for part in content.findall(f"{_OPC_TYPES}Override")
                if part.get("ContentType") == _DOCX_CONTENT_TYPE
            ]
            main_targets = [
                line.get("Target", "").removeprefix("/")
                for line in relations.findall(f"{_OPC_RELATIONSHIPS}Relationship")
                if line.get("Type") == _DOCX_MAIN_REL and line.get("TargetMode", "Internal") == "Internal"
            ]
            content_types = [part.get("ContentType", "").casefold() for part in content]
            if (len(main_parts) != 1 or main_parts[0] not in names or main_parts != main_targets
                    or any(marker in value for value in content_types for marker in _MACRO_MARKERS)):
                raise InvalidContractFile("请选择有效且不含宏的 DOCX 文件。")
    except (BadZipFile, KeyError, NotImplementedError, RuntimeError, ZipDataError, etree.XMLSyntaxError) as exc:
        raise InvalidContractFile("请选择有效的 DOCX 文件。") from exc


def store_original(root: Path, stream: BinaryIO, max_bytes: int, *, file_format: str) -> tuple[str, str, int]:
    expected_header = _DOCUMENT_HEADERS.get(file_format)
    if expected_header is None:
        raise InvalidContractFile("请选择受支持的 PDF 或 DOCX 文件。")
    root.mkdir(parents=True, exist_ok=True)
    key = f"{uuid4().hex}.{file_format}"
    temporary = root / (key + ".part")
    digest = hashlib.sha256()
    try:
        with temporary.open("xb") as output:
            header = stream.read(len(expected_header))
            if header != expected_header:
                raise InvalidContractFile(f"请选择有效的 {file_format.upper()} 文件。")
            size = len(header)
            if size > max_bytes:
                raise InvalidContractFile("文件超过上传限制。")
            digest.update(header)
            output.write(header)
            for block in iter(lambda: stream.read(64 * 1024), b""):
                size += len(block)
                if size > max_bytes:
                    raise InvalidContractFile("文件超过上传限制。")
                digest.update(block)
                output.write(block)
            if size == len(header):
                raise InvalidContractFile(f"{file_format.upper()} 文件为空。")
            output.flush()
            os.fsync(output.fileno())
        if file_format == "docx":
            _validate_docx(temporary)
        temporary.replace(root / key)
    finally:
        temporary.unlink(missing_ok=True)
    return key, digest.hexdigest(), size


def original_pdf(root: Path, key: str) -> Path:
    return original_file(root, key, file_format="pdf")


def original_file(root: Path, key: str, *, file_format: str) -> Path:
    if (file_format not in _DOCUMENT_HEADERS or not OBJECT_KEY.fullmatch(key)
            or not key.endswith(f".{file_format}")):
        raise FileNotFoundError("合同原件引用无效")
    path = root / key
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError("合同原件不可用")
    return path


def recover_orphans(session_factory, root: Path) -> int:
    # The grace period protects in-flight uploads and uncertain database commits.
    cutoff = time.time() - 86400
    removed = 0
    with session_factory() as session:
        for path in root.iterdir() if root.is_dir() else ():
            key = path.name.removesuffix(".part")
            if (not OBJECT_KEY.fullmatch(key) or path.is_symlink() or not path.is_file()
                    or path.stat().st_mtime >= cutoff):
                continue
            if path.name == key and session.scalar(
                select(ContractVersion.id).where(ContractVersion.object_key == key)
            ) is not None:
                continue
            path.unlink(missing_ok=True)
            removed += 1
    return removed
