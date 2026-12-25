from io import BytesIO
from pathlib import Path

import pytest
from docx import Document
from pypdf import PdfReader, PdfWriter
from pptx import Presentation
from pptx.util import Inches

from app.ingest.parsers import DocumentParseError, parse_document

REPO_ROOT = Path(__file__).resolve().parents[2]


def _sample_pdf_page() -> bytes:
    source = PdfReader(
        REPO_ROOT
        / "courseware/software-project-management/source-documents/v1/课件(1).pdf"
    )
    writer = PdfWriter()
    writer.add_page(source.pages[0])
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_pdf_parser_extracts_pages() -> None:
    sections = parse_document("sample.pdf", _sample_pdf_page())
    assert sections
    assert sections[0].page == 1
    assert sections[0].locator == "第 1 页"
    assert "软件过程" in sections[0].text


def test_pdf_parser_rejects_encrypted_pdf() -> None:
    writer = PdfWriter()
    writer.add_page(PdfReader(BytesIO(_sample_pdf_page())).pages[0])
    writer.encrypt("secret")
    buffer = BytesIO()
    writer.write(buffer)
    with pytest.raises(DocumentParseError, match="加密"):
        parse_document("secret.pdf", buffer.getvalue())


def test_pptx_parser_extracts_slides() -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    textbox = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    textbox.text_frame.text = "软件测试概述\n边界值测试"
    buffer = BytesIO()
    presentation.save(buffer)
    sections = parse_document("sample.pptx", buffer.getvalue())
    assert len(sections) == 1
    assert sections[0].slide == 1
    assert sections[0].locator == "第 1 张幻灯片"
    assert "边界值测试" in sections[0].text


def test_pptx_parser_handles_real_courseware() -> None:
    path = REPO_ROOT / "courseware/software-testing/source-documents/v1/03边界值测试.pptx"
    sections = parse_document(path.name, path.read_bytes())
    assert sections
    assert any(section.slide == 1 for section in sections)


def test_docx_parser_extracts_headings_and_tables() -> None:
    document = Document()
    document.add_heading("软件测试基础", level=1)
    document.add_paragraph("等价类划分把输入域划分为若干等价类。")
    document.add_heading("边界值测试", level=1)
    document.add_paragraph("边界值测试关注边界。")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "方法"
    table.cell(0, 1).text = "关注点"
    table.cell(1, 0).text = "边界值"
    table.cell(1, 1).text = "边界"
    buffer = BytesIO()
    document.save(buffer)
    sections = parse_document("sample.docx", buffer.getvalue())
    assert len(sections) == 2
    assert sections[0].locator == "章节：软件测试基础"
    assert "等价类划分" in sections[0].text
    assert "边界值" in sections[1].text


def test_markdown_parser_splits_and_rejects_errors() -> None:
    markdown = "# 第一章\n正文内容。\n\n## 小节\n更多内容。\n".encode()
    sections = parse_document("notes.md", markdown)
    assert len(sections) == 2
    assert sections[0].locator == "章节：第一章"
    assert "正文内容" in sections[0].text
    assert sections[1].locator == "章节：小节"

    with pytest.raises(DocumentParseError):
        parse_document("notes.txt", b"text")
    with pytest.raises(DocumentParseError):
        parse_document("empty.md", b"")


def test_markdown_parser_reads_real_courseware() -> None:
    path = REPO_ROOT / "courseware/easyv-engineering/source-documents/v1/19.EasyV订单支付链路.md"
    sections = parse_document(path.name, path.read_bytes())
    assert sections
    assert any("订单" in section.text for section in sections)
