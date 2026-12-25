import re
from dataclasses import dataclass

from app.ingest.parsers import ParsedSection

MAX_CHUNK_CHARS = 600
CHUNK_OVERLAP_CHARS = 80


@dataclass(frozen=True)
class ChunkDraft:
    content: str
    locator: str
    page: int | None = None
    slide: int | None = None


def _split_paragraphs(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"\n\s*\n+", text) if part.strip()]


def _split_long(paragraph: str, max_chars: int) -> list[str]:
    sentences = [part.strip() for part in re.split(r"(?<=[。！？!?；;])", paragraph) if part.strip()]
    units: list[str] = []
    buffer = ""
    for sentence in sentences:
        while len(sentence) > max_chars:
            if buffer:
                units.append(buffer)
                buffer = ""
            units.append(sentence[:max_chars])
            sentence = sentence[max_chars:]
        if not buffer:
            buffer = sentence
        elif len(buffer) + 1 + len(sentence) <= max_chars:
            buffer += " " + sentence
        else:
            units.append(buffer)
            buffer = sentence
    if buffer:
        units.append(buffer)
    return units


def split_text(text: str, max_chars: int = MAX_CHUNK_CHARS, overlap: int = CHUNK_OVERLAP_CHARS) -> list[str]:
    text = text.strip()
    if not text:
        return []
    units: list[str] = []
    for paragraph in _split_paragraphs(text):
        if len(paragraph) <= max_chars:
            units.append(paragraph)
        else:
            units.extend(_split_long(paragraph, max_chars))
    chunks: list[str] = []
    current = ""
    for unit in units:
        if not current:
            current = unit
        elif len(current) + 1 + len(unit) <= max_chars:
            current += "\n" + unit
        else:
            chunks.append(current)
            if overlap > 0:
                tail = current[-overlap:].strip()
                candidate = f"{tail}\n{unit}" if tail else unit
                current = candidate if len(candidate) <= max_chars else unit
            else:
                current = unit
    if current:
        chunks.append(current)
    return [chunk.strip() for chunk in chunks if chunk.strip()]


def chunk_sections(
    sections: list[ParsedSection],
    *,
    max_chars: int = MAX_CHUNK_CHARS,
    overlap: int = CHUNK_OVERLAP_CHARS,
) -> list[ChunkDraft]:
    chunks: list[ChunkDraft] = []
    for section in sections:
        for content in split_text(section.text, max_chars=max_chars, overlap=overlap):
            chunks.append(
                ChunkDraft(
                    content=content,
                    locator=section.locator,
                    page=section.page,
                    slide=section.slide,
                )
            )
    return chunks
