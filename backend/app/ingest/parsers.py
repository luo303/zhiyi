from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path


class DocumentParseError(ValueError):
    """User-facing parse failure; never contains document content."""


@dataclass(frozen=True)
class ParsedSection:
    text: str
    locator: str
    page: int | None = None
    slide: int | None = None


SUPPORTED_EXTENSIONS = frozenset({".pdf", ".md", ".markdown", ".docx", ".pptx"})
_MARKDOWN_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")


def _clean_text(text: str) -> str:
    return text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").strip()


def parse_document(filename: str, data: bytes) -> list[ParsedSection]:
    extension = Path(filename).suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise DocumentParseError("仅支持 PDF、Markdown、PPTX、DOCX 文件")
    if not data:
        raise DocumentParseError("文件内容为空")
    if extension == ".pdf":
        sections = _parse_pdf(data)
    elif extension in {".md", ".markdown"}:
        sections = _parse_markdown(data)
    elif extension == ".docx":
        sections = _parse_docx(data)
    else:
        sections = _parse_pptx(data)
    cleaned = [section for section in sections if section.text.strip()]
    if not cleaned:
        raise DocumentParseError("文档中没有可提取的文本")
    return cleaned


def _parse_pdf(data: bytes) -> list[ParsedSection]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise DocumentParseError("PDF 已加密，暂不支持解析")
        sections: list[ParsedSection] = []
        for number, page in enumerate(reader.pages, start=1):
            try:
                text = _clean_text(page.extract_text() or "")
            except Exception as exc:
                raise DocumentParseError(f"读取 PDF 第 {number} 页失败") from exc
            if text:
                sections.append(ParsedSection(text=text, locator=f"第 {number} 页", page=number))
        if not sections:
            raise DocumentParseError("PDF 未提取到文本，可能是扫描件（当前不支持 OCR）")
        return sections
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError("PDF 解析失败") from exc


def _parse_markdown(data: bytes) -> list[ParsedSection]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DocumentParseError("Markdown 文件必须是 UTF-8 编码") from exc
    sections: list[ParsedSection] = []
    title: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        if not buffer:
            return
        body = _clean_text("\n".join(buffer))
        if body:
            locator = f"章节：{title}" if title else "正文"
            sections.append(ParsedSection(text=body, locator=locator))

    for line in text.replace("\r\n", "\n").replace("\r", "\n").splitlines():
        match = _MARKDOWN_HEADING.match(line)
        if match:
            flush()
            title = match.group(1).strip()
            buffer = [line]
        else:
            buffer.append(line)
    flush()
    return sections


def _df_iter_blocks(document):
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, document)
        elif isinstance(child, CT_Tbl):
            yield Table(child, document)


def _parse_docx(data: bytes) -> list[ParsedSection]:
    from docx import Document

    try:
        document = Document(io.BytesIO(data))
        sections: list[ParsedSection] = []
        title: str | None = None
        buffer: list[str] = []

        def flush() -> None:
            if not buffer:
                return
            body = _clean_text("\n".join(buffer))
            if body:
                locator = f"章节：{title}" if title else "正文"
                sections.append(ParsedSection(text=body, locator=locator))

        for block in _df_iter_blocks(document):
            if hasattr(block, "text"):
                text = block.text.strip()
                if not text:
                    continue
                style_name = (block.style.name if block.style is not None else "") or ""
                is_heading = style_name.lower().startswith("heading") or style_name.startswith("标题")
                if is_heading:
                    flush()
                    title = text
                    buffer = [text]
                else:
                    buffer.append(text)
            else:
                rows: list[str] = []
                for row in block.rows:
                    cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
                    line = " | ".join(cell for cell in cells if cell)
                    if line:
                        rows.append(line)
                if rows:
                    buffer.append("\n".join(rows))
        flush()
        if not sections:
            raise DocumentParseError("DOCX 未提取到文本")
        return sections
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError("DOCX 解析失败") from exc


def _shape_texts(shape) -> list[str]:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    texts: list[str] = []
    if getattr(shape, "has_text_frame", False):
        text = shape.text_frame.text.strip()
        if text:
            texts.append(text)
    if getattr(shape, "has_table", False):
        for row in shape.table.rows:
            cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
            line = " | ".join(cell for cell in cells if cell)
            if line:
                texts.append(line)
    if getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.GROUP:
        for child in shape.shapes:
            texts.extend(_shape_texts(child))
    return texts


def _parse_pptx(data: bytes) -> list[ParsedSection]:
    from pptx import Presentation

    try:
        presentation = Presentation(io.BytesIO(data))
        sections: list[ParsedSection] = []
        for number, slide in enumerate(presentation.slides, start=1):
            parts: list[str] = []
            for shape in slide.shapes:
                parts.extend(_shape_texts(shape))
            if slide.has_notes_slide:
                notes_frame = slide.notes_slide.notes_text_frame
                if notes_frame is not None:
                    notes = notes_frame.text.strip()
                    if notes:
                        parts.append("备注：" + notes)
            text = _clean_text("\n".join(part for part in parts if part.strip()))
            if text:
                sections.append(
                    ParsedSection(text=text, locator=f"第 {number} 张幻灯片", slide=number)
                )
        if not sections:
            raise DocumentParseError("PPTX 未提取到文本")
        return sections
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError("PPTX 解析失败") from exc
