from __future__ import annotations

import io
import re
from zipfile import BadZipFile, ZipFile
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
    images: tuple[bytes, ...] = ()
    render_slide: bool = False
    layout: str = ""  # Native grid retains blank cells; text remains the historical transcript.


SUPPORTED_EXTENSIONS = frozenset({".pdf", ".md", ".markdown", ".docx", ".pptx"})
_MARKDOWN_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")


def _clean_text(text: str) -> str:
    return text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").strip()


def parse_document(filename: str, data: bytes, *, visual: bool = False) -> list[ParsedSection]:
    extension = Path(filename).suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise DocumentParseError("仅支持 PDF、Markdown、PPTX、DOCX 文件")
    if not data:
        raise DocumentParseError("文件内容为空")
    if extension in {".pptx", ".docx"}:
        try:
            with ZipFile(io.BytesIO(data)) as archive:
                if len(archive.filelist) > 20000 or sum(f.file_size for f in archive.filelist) > 256 * 1024**2:
                    raise DocumentParseError("Office 文档解压后过大")
        except BadZipFile:
            raise DocumentParseError("Office 文档格式无效") from None
    if extension == ".pdf":
        sections = _parse_pdf(data, visual)
    elif extension in {".md", ".markdown"}:
        sections = _parse_markdown(data)
    elif extension == ".docx":
        sections = _parse_docx(data, visual)
    else:
        sections = _parse_pptx(data, visual)
    if visual and sections:
        return sections
    cleaned = [section for section in sections if section.text.strip()]
    if not cleaned:
        raise DocumentParseError("文档中没有可提取的文本")
    return cleaned


def _parse_pdf(data: bytes, visual: bool) -> list[ParsedSection]:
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
                if visual:
                    sections.append(ParsedSection("", f"第 {number} 页", page=number))
                    continue
                raise DocumentParseError(f"读取 PDF 第 {number} 页失败") from exc
            if text or visual:
                sections.append(ParsedSection(text=text, locator=f"第 {number} 页", page=number))
        if not sections:
            raise DocumentParseError("PDF 未提取到文本，扫描页请开启视觉解析")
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

    fence = ""
    for line in text.replace("\r\n", "\n").replace("\r", "\n").splitlines():
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence):
                fence = ""
        match = None if fence else _MARKDOWN_HEADING.match(line)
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


def _parse_docx(data: bytes, visual: bool) -> list[ParsedSection]:
    from docx import Document

    try:
        document = Document(io.BytesIO(data))
        sections: list[ParsedSection] = []
        title: str | None = None
        buffer: list[str] = []

        images = []

        def flush() -> None:
            if not buffer and not images:
                return
            body = _clean_text("\n".join(buffer))
            if body or images:
                locator = f"章节：{title}" if title else "正文"
                sections.append(ParsedSection(body, locator, images=tuple(images)))
                images.clear()

        for block in _df_iter_blocks(document):
            if hasattr(block, "text"):
                text = block.text.strip()
                style_name = (block.style.name if block.style is not None else "") or ""
                is_heading = style_name.lower().startswith("heading") or style_name.startswith("标题")
                if is_heading:
                    flush()
                    title = text
                    buffer = [text]
                elif text:
                    buffer.append(text)
            else:
                rows: list[str] = []
                for row in block.rows:
                    cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
                    line = " | ".join(cells) if any(cells) else ""
                    if line:
                        rows.append(line)
                if rows:
                    buffer.append("\n" + "\n".join(rows) + "\n")
            if visual:
                for blip in block._element.xpath(".//a:blip"):
                    rid = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
                    part = document.part.related_parts.get(rid)
                    images.append(part.blob if part else b"")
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
            line = " | ".join(cells) if any(cells) else ""
            if line:
                texts.append(line)
    if getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.GROUP:
        for child in shape.shapes:
            texts.extend(_shape_texts(child))
    return texts


def _slide_media(slide, presentation):
    root = slide.shapes._spTree
    # A rendered page preserves connectors, grouped labels and crops.
    complex_layout = bool(root.xpath(".//p:cxnSp|.//p:graphicFrame[not(.//a:tbl)]|.//p:grpSp//p:pic|.//a:custGeom"))
    complex_layout |= len(root.xpath(".//p:sp")) >= 8
    pictures = []
    for shape in slide.shapes:
        if not hasattr(type(shape), "image"):
            continue
        try:
            if any((shape.crop_left, shape.crop_top, shape.crop_right, shape.crop_bottom, shape.rotation)):
                complex_layout = True
            if shape.width * shape.height < presentation.slide_width * presentation.slide_height * 0.003:
                continue
            pictures.append((shape.top, shape.left, shape.image.blob))
            if shape.image.ext not in {"png", "jpg", "jpeg", "bmp", "gif", "webp"}:
                complex_layout = True
        except Exception:
            complex_layout = True
    pictures.sort(key=lambda p: (p[0] // max(1, presentation.slide_height // 10), p[1]))
    return tuple(p[2] for p in pictures), complex_layout


def _parse_pptx(data: bytes, visual: bool) -> list[ParsedSection]:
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
            if text or visual:
                images, render = _slide_media(slide, presentation) if visual else ((), False)
                transcript = "\n".join(
                    " | ".join(cell for cell in line.split(" | ") if cell.strip())
                    if " | " in line else line for line in text.splitlines()
                )
                sections.append(ParsedSection(transcript, f"第 {number} 张幻灯片", slide=number,
                                              images=images, render_slide=render, layout=text))
        if not sections:
            raise DocumentParseError("PPTX 未提取到文本")
        return sections
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError("PPTX 解析失败") from exc
