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
    kind: str = "text"
    visual_id: int | None = None
    source_span: str | None = None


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


def _table_units(lines: list[str]) -> list[str]:
    rows = [[c.strip() for c in line.strip().split("|")] for line in lines]
    header = rows[0]
    # Decision tables encode one rule per column. Never collapse blank cells.
    actions = [r for r in rows[1:] if "×" in r]
    conditions = [r for r in rows[1:] if any(c in {"Y", "N"} for c in r)]
    if actions and conditions and all(len(r) == len(header) for r in rows):
        columns = [i for i, c in enumerate(header) if re.fullmatch(r"r?\d+(?:-\d+)?", c)]
        if columns and columns[0] > 0:
            label = columns[0] - 1
            rules = []
            for col in columns:
                tests = [f"{r[label]}={r[col]}" for r in conditions if r[col]]
                outcomes = [r[label] for r in actions if r[col] == "×"]
                if tests and outcomes:
                    rules.append(f"规则 {header[col]} ｜ " + "，".join(tests) + " → " + "、".join(outcomes))
            if len(rules) == len(columns):
                return rules
    return lines[1:]


def group_lines(lines: list[str], prefix: str, limit: int) -> list[str]:
    groups, current = [], ""
    for line in lines:
        if current and len(current) + len(line) + 1 > limit:
            groups.append(current)
            current = ""
        current = (current or prefix) + "\n" + line if current or prefix else line
    if current:
        groups.append(current)
    return groups


def _blocks(section: ParsedSection, limit: int, overlap: int):
    lines = (section.layout or section.text).splitlines()
    ordinary = []
    title = lines[0].strip()[:100] if lines else ""

    def flush():
        for part in split_text("\n".join(ordinary), limit, overlap):
            yield "text", part
        ordinary.clear()

    i = 0
    while i < len(lines):
        marker = re.match(r"^\s*(`{3,}|~{3,})(.*)", lines[i])
        if marker:
            yield from flush()
            start = i
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(marker[1]):
                i += 1
            i = min(len(lines), i + 1)
            kind = "diagram" if marker[2].strip().lower() == "mermaid" else "code"
            block = "\n".join(lines[start:i])
            if len(block) <= 4000:
                yield kind, block
            else:
                for part in group_lines(lines[start + 1:i], lines[start], 3800):
                    yield kind, part
        elif "|" in lines[i] and i + 1 < len(lines) and "|" in lines[i+1]:
            yield from flush()
            start = i
            while i < len(lines) and "|" in lines[i]:
                i += 1
            rows = lines[start:i]
            prefix = (title + "\n" if start > 0 else "") + rows[0]
            for group in group_lines(_table_units(rows), prefix, limit):
                yield "table", group
        else:
            ordinary.append(lines[i])
            i += 1
    yield from flush()


def chunk_sections(
    sections: list[ParsedSection],
    *,
    max_chars: int = MAX_CHUNK_CHARS,
    overlap: int = CHUNK_OVERLAP_CHARS,
) -> list[ChunkDraft]:
    chunks = []
    for section in sections:
        for kind, content in _blocks(section, max_chars, overlap):
            for start in range(0, len(content), 6000):
                chunks.append(ChunkDraft(content[start:start+6000], section.locator, section.page, section.slide, kind))
    return chunks
