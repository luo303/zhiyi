from app.ingest.chunking import chunk_sections, split_text
from app.ingest.parsers import ParsedSection


def test_split_text_respects_max_length() -> None:
    text = "。".join(["这是一个用于测试切分的句子"] * 80) + "。"
    chunks = split_text(text, max_chars=120, overlap=20)
    assert chunks
    assert all(chunk.strip() for chunk in chunks)
    assert max(len(chunk) for chunk in chunks) <= 120


def test_short_section_is_one_chunk() -> None:
    chunks = split_text("# 标题\n\n简短内容。", max_chars=600)
    assert chunks == ["# 标题\n简短内容。"]


def test_chunk_sections_carries_locator_and_page() -> None:
    sections = [
        ParsedSection(text="第一页的内容。", locator="第 3 页", page=3),
        ParsedSection(text="第二页的内容。", locator="第 4 页", page=4),
    ]
    chunks = chunk_sections(sections)
    assert [chunk.locator for chunk in chunks] == ["第 3 页", "第 4 页"]
    assert [chunk.page for chunk in chunks] == [3, 4]


def test_long_section_preserves_slide_metadata() -> None:
    long_text = "。".join(["幻灯片中的长内容"] * 100) + "。"
    sections = [ParsedSection(text=long_text, locator="第 2 张幻灯片", slide=2)]
    chunks = chunk_sections(sections, max_chars=150, overlap=0)
    assert len(chunks) > 1
    assert all(chunk.slide == 2 for chunk in chunks)
    assert all(chunk.locator == "第 2 张幻灯片" for chunk in chunks)
