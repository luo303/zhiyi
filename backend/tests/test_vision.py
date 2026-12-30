import io
from pathlib import Path

import pytest
from docx import Document
from PIL import Image
from pydantic import ValidationError
from pypdf import PdfReader, PdfWriter

from app.clients import vision
from app.ingest.chunking import chunk_sections
from app.ingest.enrichment import visual_chunks
from app.ingest.parsers import ParsedSection, parse_document
from app.ingest.render import candidates, normalize_picture
from app.study import parse_study

ROOT = Path(__file__).resolve().parents[2] / "courseware"


def test_real_pictures_and_complex_slide():
    ppt = next(ROOT.rglob("07*.pptx"))
    data = ppt.read_bytes()
    sections = parse_document(ppt.name, data, visual=True)
    dual = sections[20]
    assert dual.text == "21" and len(dual.images) == 2
    assert [Image.open(io.BytesIO(pic)).width for pic in dual.images] == [264, 267]
    assert len(sections[56].images) == 1
    ppt = next(ROOT.rglob("06*.pptx"))
    assert parse_document(ppt.name, ppt.read_bytes(), visual=True)[64].render_slide


def test_scan_only_pdf_is_rendered():
    reader = PdfReader(next(ROOT.rglob("*.pdf")))
    pdf = PdfWriter()
    pdf.add_page(reader.pages[212])
    out = io.BytesIO()
    pdf.write(out)
    data = out.getvalue()
    sections = parse_document("scan.pdf", data, visual=True)
    assert not sections[0].text
    item, = candidates(data, sections, "smart")
    assert item.png.startswith(b"\x89PNG") and item.section == 0


def test_native_rules_and_mermaid():
    ppt = next(ROOT.rglob("05*.pptx"))
    section = parse_document(ppt.name, ppt.read_bytes())[11]
    table = "\n".join(c.content for c in chunk_sections([section]) if c.kind == "table")
    assert table.count("规则 ") == 8
    assert any("规则 7 " in line and "跳到下一章去读" in line for line in table.splitlines())
    diagrams = []
    for md in ROOT.rglob("*.md"):
        diagrams.extend(c.content for c in chunk_sections(parse_document(md.name, md.read_bytes()))
                        if c.kind == "diagram")
    assert len(diagrams) == 4
    assert all(t.startswith("```mermaid") and t.endswith("```") for t in diagrams)


def test_docx_picture_only():
    doc = Document()
    img, data = io.BytesIO(), io.BytesIO()
    Image.new("RGB", (48, 48), "blue").save(img, "PNG")
    doc.add_picture(img)
    doc.save(data)
    section, = parse_document("picture.docx", data.getvalue(), visual=True)
    assert normalize_picture(section.images[0]).startswith(b"\x89PNG")


def test_visual_protocol_and_invalid_responses(monkeypatch):
    def request(config, payload):
        assert payload["stream"] is False
        assert payload["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
        return {"choices": [{"message": {"content": '```json\n{"type":"text","text":"事实"}\n```'}}]}

    monkeypatch.setattr(vision, "_request", request)
    assert vision.recognize({"model": "vl"}, b"sample", "").text == "事实"
    for invalid in [
        {"type": "table", "headers": ["a", "b"], "rows": [["x"]]},
        {"type": "flowchart", "nodes": ["A"], "edges": [{"source": "A", "target": "B"}]},
        {"type": "text"},
    ]:
        with pytest.raises(ValidationError):
            vision.Extraction.model_validate(invalid)
    with pytest.raises(vision.VisionError):
        vision.vision_url("http://localhost")
    with pytest.raises(vision.VisionError):
        vision.PublicHTTPS("127.0.0.1").connect()


def test_coarse_recognition_uses_plain_text_prompt_and_marks_uncertain(monkeypatch):
    payloads = []

    def request(config, payload):
        payloads.append(payload)
        return {"choices": [{"message": {"content": "粗体标题\n关键数值：42"}}]}

    monkeypatch.setattr(vision, "_request", request)
    result = vision.recognize_coarse({"model": "vl"}, b"sample", "上文")
    assert result.type == "text" and result.text == "粗体标题\n关键数值：42"
    assert result.uncertain == ["仅粗略转写，未经结构化校验"]
    prompt = payloads[0]["messages"][0]["content"]
    assert prompt == vision.COARSE_PROMPT and '{"type"' not in prompt and "不输出 JSON" in prompt
    assert payloads[0]["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_coarse_recognition_rejects_empty_or_truncated_output(monkeypatch):
    for answer in ({"choices": [{"message": {"content": "  "}}]},
                   {"choices": [{"message": {"content": "半截"}, "finish_reason": "length"}]}):
        monkeypatch.setattr(vision, "_request", lambda config, payload, a=answer: a)
        with pytest.raises(vision.VisionError) as failure:
            vision.recognize_coarse({"model": "vl"}, b"sample", "")
        assert not failure.value.coarse and not failure.value.fatal


def test_structured_failures_are_marked_for_coarse_fallback(monkeypatch):
    cases = [
        {"choices": [{"message": {"content": "半截"}, "finish_reason": "length"}]},
        {"choices": [{"message": {"content": "不是 JSON"}}]},
        {"choices": [{"message": {"content": '{"type":"table","headers":["a"],"rows":[]}'}}]},
    ]
    for answer in cases:
        monkeypatch.setattr(vision, "_request", lambda config, payload, a=answer: a)
        with pytest.raises(vision.VisionError) as failure:
            vision.recognize({"model": "vl"}, b"sample", "")
        assert failure.value.coarse and not failure.value.retry and not failure.value.fatal


def test_visual_chunks_keep_rows_and_flag_uncertainty():
    result = vision.Extraction(type="table", headers=["编号", "数值"],
                               rows=[[str(i), "例" * 180] for i in range(10)] + [["11", None]])
    chunks = visual_chunks(ParsedSection("示例", "第 2 页", page=2), result, 22, "图 1")
    assert len(chunks) > 1 and all(c.visual_id == 22 and "编号 | 数值" in c.content for c in chunks)
    assert all(c.kind == "visual_uncertain" for c in chunks)
    assert chunks[-1].source_span.endswith("11")
    assert not parse_study("|问题|答案|来源|\n|---|---|---|\n|问|答|[1]|",
                           [{"index": 1, "kind": "visual_uncertain"}])


def test_flowchart_keeps_grouped_condition_labels(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "vision_image_max_edge", 1024)
    data = next(ROOT.rglob("06*.pptx")).read_bytes()
    sections = [ParsedSection("", str(i), slide=i, render_slide=i == 65) for i in range(1, 75)]
    item, = candidates(data, sections, "smart")
    assert item.section == 64 and item.kind == "page" and not item.error
    with Image.open(io.BytesIO(item.png)) as image:
        assert image.size == (1024, 768)
        # The red “声明语句” label disappears with unscaled legacy group coordinates.
        label = image.crop((794, 215, 899, 255)).convert("RGB")
        assert sum(r > 180 and g < 100 and b < 100 for r, g, b in label.get_flattened_data()) > 100


def test_full_slides_preserve_indices_across_blank_page(monkeypatch):
    from pptx import Presentation
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "vision_image_max_edge", 512)
    deck = Presentation()
    for color in ("red", None, "blue"):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        if color:
            image = io.BytesIO()
            Image.new("RGB", (48, 48), color).save(image, "PNG")
            slide.shapes.add_picture(image, 0, 0, deck.slide_width, deck.slide_height)
    out = io.BytesIO()
    deck.save(out)
    data = out.getvalue()
    sections = parse_document("colors.pptx", data, visual=True)
    pages = list(candidates(data, sections, "full"))
    assert [(p.section, p.kind) for p in pages] == [(0, "page"), (2, "page")]
    for page, rgb in zip(pages, [(255, 0, 0), (0, 0, 255)]):
        with Image.open(io.BytesIO(page.png)) as img:
            assert img.convert("RGB").getpixel((50, 50)) == rgb


def test_failed_slide_keeps_embedded_picture():
    buf = io.BytesIO()
    Image.new("RGB", (12, 12), "blue").save(buf, "PNG")
    section = ParsedSection("示例", "第 1 张幻灯片", slide=1, images=(buf.getvalue(),))
    failed, picture = candidates(b"invalid", [section], "full")
    assert failed.error and not failed.png
    assert picture.kind == "image" and picture.original == buf.getvalue()


def test_visual_client_disallows_private_destinations_and_provider_errors(monkeypatch):
    from app.core.config import get_settings
    from app.core.security import encrypt_secret

    config = {"base_url": "https://example.com/v1", "model": "vision",
              "api_key_ciphertext": encrypt_secret("test-secret", get_settings())}

    class Endpoint:
        status = 401

        def __init__(self, host, port, timeout):
            assert host == "example.com"

        def request(self, method, path, data, headers):
            assert path == "/v1/chat/completions" and method == "POST"
            assert headers["Authorization"] == "Bearer test-secret"

        def getresponse(self):
            return self

        def close(self):
            pass

    monkeypatch.setattr(vision, "PublicHTTPS", Endpoint)
    with pytest.raises(vision.VisionError) as failure:
        vision.recognize(config, b"png", "test")
    assert failure.value.fatal and not failure.value.retry and "secret" not in str(failure.value)
    Endpoint.status = 429
    with pytest.raises(vision.VisionError) as busy:
        vision.recognize(config, b"png", "test")
    assert busy.value.retry


def test_flowchart_arrows_and_conditions_are_searchable():
    result = vision.Extraction(type="flowchart", nodes=["B", "C"],
                               edges=[vision.Edge(source="B", target="C", condition="成立"),
                                      vision.Edge(source="C", target="B")])
    chunk, = visual_chunks(ParsedSection("21", "第 21 张幻灯片", slide=21), result, 41, "图 2")
    assert "B （成立）→ C" in chunk.content and "C → B" in chunk.content
    assert chunk.source_span == "图 2" and chunk.visual_id == 41
