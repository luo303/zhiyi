from app.api.chat import _extract_citations

CONTEXTS = [
    {
        "chunk_id": 11,
        "document_id": 1,
        "document_title": "a.md",
        "locator": "章节：A",
        "page": None,
        "slide": None,
        "content": "A 的内容",
    },
    {
        "chunk_id": 12,
        "document_id": 1,
        "document_title": "a.md",
        "locator": "章节：B",
        "page": None,
        "slide": None,
        "content": "B 的内容",
    },
]


def test_citations_are_mapped_to_valid_contexts() -> None:
    citations = _extract_citations("见 [1] 和【2】，忽略 [3] 与 [0] 以及重复 [1]", CONTEXTS)
    assert [item["index"] for item in citations] == [1, 2]
    assert citations[0]["chunk_id"] == 11
    assert citations[1]["document_title"] == "a.md"
    assert citations[1]["snippet"] == "B 的内容"


def test_citations_empty_when_model_does_not_cite() -> None:
    assert _extract_citations("没有引用。", CONTEXTS) == []
