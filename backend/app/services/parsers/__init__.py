"""Pluggable multi-format document parsers (PDF, DOCX, PPTX, TXT, MD, CSV, XLSX)."""

from __future__ import annotations

import csv
import io
import logging
import math
import re
import zipfile
import zlib
from pathlib import Path
from typing import Callable
from xml.etree import ElementTree as ET
from xml.parsers import expat

from app.services.pdf_parser import (
    ParsedDocument,
    ParsedPage,
    PdfError,
    PdfParseError,
    TextBlock,
    inspect_pdf,
    parse_pdf,
)

logger = logging.getLogger(__name__)

PDF_EXTENSIONS = {".pdf"}
ZIP_BASED_EXTENSIONS = {".docx", ".pptx", ".xlsx"}
TEXT_EXTENSIONS = {".txt", ".md", ".csv"}
SUPPORTED_EXTENSIONS = PDF_EXTENSIONS | ZIP_BASED_EXTENSIONS | TEXT_EXTENSIONS

MIME_BY_EXTENSION = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
}
ALLOWED_CONTENT_TYPES = {
    "",
    "application/octet-stream",
    "application/pdf",
    "application/x-pdf",
    "text/plain",
    "text/markdown",
    "text/csv",
    "text/x-markdown",
    "application/csv",
    *MIME_BY_EXTENSION.values(),
}
MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_MEMBER_BYTES = 50 * 1024 * 1024
MAX_XLSX_ROWS_PER_SHEET = 50_000
MAX_XLSX_COLS = 16_384


class _UnsafeXmlError(ValueError):
    """Raised when an XML payload declares a DTD, entity, or external reference."""


def _safe_xml_fromstring(raw: bytes) -> ET.Element:
    """Parse XML strictly forbidding DTDs, entity declarations, and external entities."""
    builder = ET.TreeBuilder()
    parser = expat.ParserCreate(None, "}")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def _reject(*_args, **_kwargs):
        raise _UnsafeXmlError("Unsafe XML construct rejected.")

    def _norm(name: str) -> str:
        if "}" in name:
            uri, local = name.rsplit("}", 1)
            return f"{{{uri}}}{local}"
        return name

    def _start(tag: str, attrs: dict[str, str]) -> None:
        builder.start(_norm(tag), {_norm(k): v for k, v in attrs.items()})

    def _end(tag: str) -> None:
        builder.end(_norm(tag))

    parser.StartDoctypeDeclHandler = _reject
    parser.EntityDeclHandler = _reject
    parser.UnparsedEntityDeclHandler = _reject
    parser.NotationDeclHandler = _reject
    parser.ExternalEntityRefHandler = _reject
    parser.StartElementHandler = _start
    parser.EndElementHandler = _end
    parser.CharacterDataHandler = builder.data
    parser.Parse(raw, True)
    return builder.close()


def extension_of(filename: str | None) -> str:
    return Path(filename or "").suffix.lower()


def validate_magic(ext: str, data: bytes) -> None:
    if ext == ".pdf":
        if b"%PDF-" not in data[:1024]:
            raise PdfParseError("This file isn't a valid PDF (missing the %PDF header).")
        return
    if ext in ZIP_BASED_EXTENSIONS:
        if data[:4] != b"PK\x03\x04":
            raise PdfParseError(f"This {ext[1:].upper()} file is malformed (invalid ZIP container).")
        return
    if ext in TEXT_EXTENSIONS:
        sample = data[:4096]
        if b"\x00" in sample:
            raise PdfParseError("This text file appears to contain binary data.")
        try:
            sample.decode("utf-8")
        except UnicodeDecodeError:
            try:
                sample.decode("latin-1")
            except Exception as exc:  # pragma: no cover
                raise PdfParseError("This text file could not be decoded.") from exc
        return
    raise PdfParseError("Unsupported file type. Supported formats: PDF, DOCX, PPTX, TXT, MD, CSV, XLSX.")


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


_TEXT_PAGE_CHARS = 3000


def _chunk_text_segment(segment: str, page_chars: int = _TEXT_PAGE_CHARS) -> list[str]:
    if len(segment) <= page_chars:
        return [segment]
    paragraphs = re.split(r"(\n\s*\n)", segment)
    pages: list[str] = []
    buf: list[str] = []
    buf_len = 0

    def flush() -> None:
        nonlocal buf, buf_len
        if buf:
            joined = "".join(buf).strip()
            if joined:
                pages.append(joined)
            buf = []
            buf_len = 0

    def push_piece(piece: str) -> None:
        nonlocal buf_len
        if len(piece) > page_chars:
            lines = piece.splitlines(keepends=True)
            if len(lines) > 1:
                for ln in lines:
                    if len(ln) > page_chars:
                        flush()
                        for i in range(0, len(ln), page_chars):
                            part = ln[i : i + page_chars]
                            if part.strip():
                                pages.append(part)
                    elif buf_len + len(ln) > page_chars and buf:
                        flush()
                        buf.append(ln)
                        buf_len += len(ln)
                    else:
                        buf.append(ln)
                        buf_len += len(ln)
            else:
                flush()
                for i in range(0, len(piece), page_chars):
                    part = piece[i : i + page_chars]
                    if part.strip():
                        pages.append(part)
            return
        if buf_len + len(piece) > page_chars and buf:
            flush()
        buf.append(piece)
        buf_len += len(piece)

    for part in paragraphs:
        if not part:
            continue
        if re.fullmatch(r"\n\s*\n", part):
            if buf:
                buf.append(part)
                buf_len += len(part)
            continue
        push_piece(part)
    flush()
    return pages or [segment]


def _split_into_pages(text: str) -> list[str]:
    if "\f" in text:
        pages: list[str] = []
        for segment in text.split("\f"):
            pages.extend(_chunk_text_segment(segment))
        return pages
    return _chunk_text_segment(text)


def _estimate_pages(text: str) -> int:
    return max(1, len(_split_into_pages(text)))


def _plain_text_parsed(text: str, *, markdown: bool = False, max_pages: int | None = None) -> ParsedDocument:
    page_texts = _split_into_pages(text)
    if max_pages is not None and len(page_texts) > max_pages:
        raise PdfParseError(f"This document exceeds the {max_pages}-page limit for your plan.")
    pages: list[ParsedPage] = []
    for idx, page_text in enumerate(page_texts, start=1):
        blocks: list[TextBlock] = []
        current_section: str | None = None
        for raw_para in re.split(r"\n\s*\n", page_text):
            para = raw_para.strip()
            if not para:
                continue
            is_heading = False
            heading_text = para
            if markdown:
                lines = [ln for ln in para.splitlines() if ln.strip()]
                if len(lines) == 1 and re.match(r"^#{1,6}\s+", lines[0]):
                    is_heading = True
                    heading_text = re.sub(r"^#{1,6}\s+", "", lines[0]).strip()
                else:
                    lines = [re.sub(r"^#{1,6}\s+", "", ln).strip() for ln in lines]
                    para = " ".join(lines)
            if is_heading:
                current_section = heading_text
                blocks.append(TextBlock(page_number=idx, text=heading_text, is_heading=True, section_title=heading_text))
            else:
                blocks.append(TextBlock(page_number=idx, text=para, section_title=current_section))
        if not blocks and page_text.strip():
            blocks.append(TextBlock(page_number=idx, text=page_text.strip()))
        pages.append(ParsedPage(page_number=idx, blocks=blocks))
    for page in pages:
        page.text = "\n\n".join(
            (f"## {b.text}" if b.is_heading else b.text) for b in page.blocks
        )
    if not any(p.blocks for p in pages):
        raise PdfParseError("No readable text could be extracted from this file.")
    return ParsedDocument(page_count=len(pages), pages=pages, is_scanned=False, ocr_pages=0)


def _csv_body(data: bytes) -> str:
    text = _decode_text(data)
    try:
        dialect = csv.Sniffer().sniff(text[:2048], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        raise PdfParseError("This CSV file is empty.")
    header = [cell.strip() for cell in rows[0]]
    lines: list[str] = []
    for row in rows[1:]:
        pairs = []
        for col, cell in enumerate(row):
            value = cell.strip()
            if not value:
                continue
            label = header[col] if col < len(header) and header[col] else f"Column {col + 1}"
            pairs.append(f"{label}: {value}")
        if pairs:
            lines.append("; ".join(pairs) + ".")
    if not lines:
        # Header-only CSV: emit the header row as content.
        lines = [" | ".join(header)]
    return "\n\n".join(lines)


def _csv_parsed(data: bytes, *, max_pages: int | None = None) -> ParsedDocument:
    body = _csv_body(data)
    parsed = _plain_text_parsed(body, max_pages=max_pages)
    for page in parsed.pages:
        for block in page.blocks:
            block.section_title = "CSV Data"
            break
    return parsed


class _SafeZipFile(zipfile.ZipFile):
    """ZipFile that enforces cumulative decompressed bytes on actual read member bytes."""

    def __init__(self, file_obj: io.BytesIO, *, max_bytes: int, max_member_bytes: int = MAX_MEMBER_BYTES) -> None:
        super().__init__(file_obj)
        self._max_bytes = max_bytes
        self._max_member_bytes = min(max_bytes, max_member_bytes)
        self._bytes_read = 0

    def read(self, name: str | zipfile.ZipInfo, pwd: bytes | None = None) -> bytes:
        if pwd is not None:
            raise PdfParseError("Encrypted ZIP containers are not supported.")
        info = name if isinstance(name, zipfile.ZipInfo) else self.getinfo(name)
        if info.flag_bits & 0x1:
            raise PdfParseError("Encrypted ZIP containers are not supported.")
        member_bytes = 0
        chunks: list[bytes] = []
        try:
            with self.open(info, "r") as member:
                while True:
                    chunk = member.read(65536)
                    if not chunk:
                        break
                    member_bytes += len(chunk)
                    self._bytes_read += len(chunk)
                    if member_bytes > self._max_member_bytes or self._bytes_read > self._max_bytes:
                        raise PdfParseError("This document is too large after decompression.")
                    chunks.append(chunk)
        except (zipfile.BadZipFile, zlib.error, RuntimeError) as exc:
            if isinstance(exc, RuntimeError) and "encrypted" in str(exc).lower():
                raise PdfParseError("Encrypted ZIP containers are not supported.") from exc
            if isinstance(exc, (zipfile.BadZipFile, zlib.error)):
                raise PdfParseError("This file could not be opened (invalid ZIP container).") from exc
            raise
        return b"".join(chunks)


def _safe_zip(data: bytes) -> _SafeZipFile:
    # Bound decompression relative to the compressed file as well as an absolute cap.
    limit = min(MAX_UNCOMPRESSED_BYTES, max(len(data) * 20, 10 * 1024 * 1024))
    try:
        zf = _SafeZipFile(io.BytesIO(data), max_bytes=limit)
    except zipfile.BadZipFile as exc:
        raise PdfParseError("This file could not be opened (invalid ZIP container).") from exc
    infos = zf.infolist()
    if len(infos) > 10_000:
        zf.close()
        raise PdfParseError("This document is too large after decompression.")
    if any(info.flag_bits & 0x1 for info in infos):
        zf.close()
        raise PdfParseError("Encrypted ZIP containers are not supported.")
    total = sum(max(0, info.file_size) for info in infos)
    if total > limit:
        zf.close()
        raise PdfParseError("This document is too large after decompression.")
    return zf


def _read_xml(zf: zipfile.ZipFile, name: str) -> ET.Element | None:
    try:
        raw = zf.read(name)
    except KeyError:
        return None
    try:
        return _safe_xml_fromstring(raw)
    except _UnsafeXmlError as exc:
        raise PdfParseError("This document contains unsupported or unsafe XML declarations.") from exc
    except (expat.ExpatError, ET.ParseError):
        return None


def _docx_parsed(data: bytes, *, max_pages: int | None = None) -> ParsedDocument:
    with _safe_zip(data) as zf:
        root = _read_xml(zf, "word/document.xml")
    if root is None:
        raise PdfParseError("This DOCX file has no readable document body.")
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paragraphs: list[tuple[bool, str]] = []
    for para in root.iter(f"{W}p"):
        texts: list[str] = []
        for t in para.iter(f"{W}t"):
            if t.text:
                texts.append(t.text)
        text = re.sub(r"\s+", " ", "".join(texts)).strip()
        if not text:
            continue
        style = ""
        ppr = para.find(f"{W}pPr")
        if ppr is not None:
            pstyle = ppr.find(f"{W}pStyle")
            if pstyle is not None:
                style = pstyle.get(f"{W}val") or ""
        style_key = re.sub(r"\s+", "", style).lower()
        is_heading = style_key.startswith("heading") or style_key in {"title", "subtitle"}
        paragraphs.append((is_heading, text))
    if not paragraphs:
        raise PdfParseError("No readable text could be extracted from this DOCX file.")
    full_text = "\n\n".join(text for _, text in paragraphs)
    page_count = max(1, int(math.ceil(len(full_text) / 3000)))
    if max_pages is not None and page_count > max_pages:
        raise PdfParseError(f"This document exceeds the {max_pages}-page limit for your plan.")
    pages: list[ParsedPage] = []
    per_page = max(1, int(math.ceil(len(paragraphs) / page_count)))
    for p_idx in range(page_count):
        chunk = paragraphs[p_idx * per_page : (p_idx + 1) * per_page]
        blocks: list[TextBlock] = []
        section: str | None = None
        for is_heading, text in chunk:
            if is_heading:
                section = text
                blocks.append(TextBlock(page_number=p_idx + 1, text=text, is_heading=True, section_title=text))
            else:
                blocks.append(TextBlock(page_number=p_idx + 1, text=text, section_title=section))
        if blocks:
            pages.append(ParsedPage(page_number=p_idx + 1, blocks=blocks))
    if not pages:
        pages = [ParsedPage(page_number=1, blocks=[TextBlock(page_number=1, text=full_text)])]
    for page in pages:
        page.text = "\n\n".join((f"## {b.text}" if b.is_heading else b.text) for b in page.blocks)
    return ParsedDocument(page_count=len(pages), pages=pages, is_scanned=False, ocr_pages=0)


def _pptx_parsed(data: bytes, *, max_pages: int | None = None) -> ParsedDocument:
    with _safe_zip(data) as zf:
        slide_names = sorted(
            (n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
            key=lambda n: int(re.search(r"slide(\d+)\.xml", n).group(1)),  # type: ignore[union-attr]
        )
        if not slide_names:
            raise PdfParseError("No slides could be found in this PPTX file.")
        if max_pages is not None and len(slide_names) > max_pages:
            raise PdfParseError(f"This document exceeds the {max_pages}-page limit for your plan.")
        pages: list[ParsedPage] = []
        A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
        for idx, name in enumerate(slide_names, start=1):
            root = _read_xml(zf, name)
            if root is None:
                continue
            blocks: list[TextBlock] = []
            seen: list[str] = []
            for para in root.iter(f"{A}p"):
                text = " ".join(t.text or "" for t in para.iter(f"{A}t")).strip()
                text = re.sub(r"\s+", " ", text)
                if text and text not in seen:
                    seen.append(text)
                    blocks.append(TextBlock(page_number=idx, text=text))
            if blocks:
                blocks[0].is_heading = True
                blocks[0].section_title = blocks[0].text
                for block in blocks[1:]:
                    block.section_title = blocks[0].text
                page = ParsedPage(page_number=idx, blocks=blocks)
                page.text = "\n\n".join((f"## {b.text}" if b.is_heading else b.text) for b in blocks)
                pages.append(page)
    if not pages:
        raise PdfParseError("No readable text could be extracted from this PPTX file.")
    return ParsedDocument(page_count=len(pages), pages=pages, is_scanned=False, ocr_pages=0)


def _xlsx_col_index(cell_ref: str | None) -> int | None:
    if not cell_ref:
        return None
    match = re.match(r"^([A-Za-z]+)", cell_ref.strip())
    if not match:
        return None
    index = 0
    for ch in match.group(1).upper():
        index = index * 26 + (ord(ch) - ord("A") + 1)
    col = index - 1
    return col if 0 <= col < MAX_XLSX_COLS else None


def _xlsx_parsed(data: bytes, *, max_pages: int | None = None) -> ParsedDocument:
    with _safe_zip(data) as zf:
        shared: list[str] = []
        ss_root = _read_xml(zf, "xl/sharedStrings.xml")
        if ss_root is not None:
            ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
            for si in ss_root.iter(f"{ns}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{ns}t")))
        sheet_names = sorted(
            (n for n in zf.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
            key=lambda n: int(re.search(r"sheet(\d+)\.xml", n).group(1)),  # type: ignore[union-attr]
        )
        if not sheet_names:
            raise PdfParseError("No sheets could be found in this XLSX file.")
        if max_pages is not None and len(sheet_names) > max_pages:
            raise PdfParseError(f"This document exceeds the {max_pages}-page limit for your plan.")
        pages: list[ParsedPage] = []
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        for idx, name in enumerate(sheet_names, start=1):
            root = _read_xml(zf, name)
            if root is None:
                continue
            rows: list[dict[int, str]] = []
            truncated_rows = False
            for row in root.iter(f"{ns}row"):
                row_map: dict[int, str] = {}
                next_col = 0
                for cell in row.iter(f"{ns}c"):
                    col = _xlsx_col_index(cell.get("r"))
                    if col is None:
                        col = next_col
                    next_col = col + 1
                    if col >= MAX_XLSX_COLS:
                        continue
                    ctype = cell.get("t")
                    v = cell.find(f"{ns}v")
                    inline = cell.find(f"{ns}is")
                    val = ""
                    if ctype == "s" and v is not None and v.text and v.text.isdigit():
                        pos = int(v.text)
                        val = shared[pos] if pos < len(shared) else ""
                    elif ctype == "inlineStr" and inline is not None:
                        val = "".join(t.text or "" for t in inline.iter(f"{ns}t"))
                    elif ctype == "b" and v is not None and v.text is not None:
                        val = "TRUE" if v.text.strip() in {"1", "true", "TRUE"} else "FALSE"
                    elif v is not None and v.text:
                        val = v.text
                    cleaned = val.strip()
                    if cleaned:
                        row_map[col] = cleaned
                if row_map:
                    if len(rows) >= MAX_XLSX_ROWS_PER_SHEET:
                        truncated_rows = True
                        break
                    rows.append(row_map)
            if not rows:
                continue
            header = rows[0]
            lines: list[str] = []
            for row_map in rows[1:] or [header]:
                pairs = []
                for col in sorted(row_map):
                    value = row_map[col]
                    label = header.get(col, "") if row_map is not header else ""
                    pairs.append(f"{label}: {value}" if label else value)
                if pairs:
                    lines.append("; ".join(pairs) + ".")
            if truncated_rows:
                logger.warning(
                    "XLSX sheet %s exceeded %d non-empty rows; remaining rows truncated.",
                    name,
                    MAX_XLSX_ROWS_PER_SHEET,
                )
                lines.append(
                    f"[Note: Sheet {idx} truncated after {MAX_XLSX_ROWS_PER_SHEET} non-empty rows.]"
                )
            blocks = [TextBlock(page_number=idx, text=line, section_title=f"Sheet {idx}") for line in lines]
            if blocks:
                page = ParsedPage(page_number=idx, blocks=blocks)
                page.text = "\n\n".join(b.text for b in blocks)
                pages.append(page)
    if not pages:
        raise PdfParseError("No readable data could be extracted from this XLSX file.")
    return ParsedDocument(page_count=len(pages), pages=pages, is_scanned=False, ocr_pages=0)


def parse_file(
    data: bytes,
    *,
    filename: str | None,
    password: str | None = None,
    progress_callback: Callable[[str, int], None] | None = None,
    max_pages: int | None = None,
) -> ParsedDocument:
    ext = extension_of(filename)
    if ext == ".pdf" or (not ext and b"%PDF-" in data[:1024]):
        return parse_pdf(
            data,
            password=password,
            progress_callback=progress_callback,
            max_pages=max_pages,
        )
    if ext not in SUPPORTED_EXTENSIONS:
        raise PdfParseError(
            "Unsupported file type. Supported formats: PDF, DOCX, PPTX, TXT, MD, CSV, XLSX."
        )
    validate_magic(ext, data)
    if progress_callback:
        progress_callback("parsing", 30)
    if ext in {".txt", ".md"}:
        parsed = _plain_text_parsed(_decode_text(data), markdown=(ext == ".md"), max_pages=max_pages)
    elif ext == ".csv":
        parsed = _csv_parsed(data, max_pages=max_pages)
    elif ext == ".docx":
        parsed = _docx_parsed(data, max_pages=max_pages)
    elif ext == ".pptx":
        parsed = _pptx_parsed(data, max_pages=max_pages)
    else:
        parsed = _xlsx_parsed(data, max_pages=max_pages)
    if max_pages is not None and parsed.page_count > max_pages:
        raise PdfParseError(f"This document exceeds the {max_pages}-page limit for your plan.")
    if progress_callback:
        progress_callback("parsing", 45)
    return parsed


def inspect_file(data: bytes, *, filename: str | None) -> dict:
    """Lightweight metadata for upload validation across supported formats."""
    ext = extension_of(filename)
    if ext == ".pdf" or (not ext and b"%PDF-" in data[:1024]):
        return inspect_pdf(data)
    if ext not in SUPPORTED_EXTENSIONS:
        raise PdfParseError(
            "Unsupported file type. Supported formats: PDF, DOCX, PPTX, TXT, MD, CSV, XLSX."
        )
    validate_magic(ext, data)
    title = re.sub(r"[_]+", " ", Path(filename or "").stem).strip()
    page_count = 1
    try:
        if ext == ".pptx":
            with _safe_zip(data) as zf:
                page_count = max(1, len([n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]))
        elif ext == ".xlsx":
            with _safe_zip(data) as zf:
                page_count = max(1, len([n for n in zf.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)]))
        elif ext == ".docx":
            with _safe_zip(data) as zf:
                try:
                    info = zf.getinfo("word/document.xml")
                except KeyError as exc:
                    raise PdfParseError("This DOCX file has no readable document body.") from exc
                if info.flag_bits & 0x1:
                    raise PdfParseError("Encrypted ZIP containers are not supported.")
                # Read safely to catch disguised bombs / XML DTD payloads on upload.
                if _read_xml(zf, "word/document.xml") is None:
                    raise PdfParseError("This DOCX file has no readable document body.")
            page_count = 1
        elif ext == ".csv":
            page_count = _estimate_pages(_csv_body(data))
        else:
            text = _decode_text(data)
            page_count = _estimate_pages(text)
    except PdfParseError:
        raise
    except Exception:
        page_count = 1
    return {"page_count": page_count, "requires_password": False, "title": title[:240]}
