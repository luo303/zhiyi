import hashlib
import itertools
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from weakref import WeakValueDictionary

from psycopg.types.json import Jsonb

from app.clients import storage, vision
from app.core.config import get_settings
from app.db.connection import connect
from app.ingest.chunking import ChunkDraft, chunk_sections, group_lines, split_text
from app.ingest.parsers import DocumentParseError, ParsedSection
from app.ingest.render import candidates, normalize_picture

_limits = WeakValueDictionary()
_lock = threading.Lock()


def visual_chunks(section: ParsedSection, result: vision.Extraction, visual_id: int, label: str):
    if result.type == "decorative":
        return []
    heading = section.text.split("\n", 1)[0][:80].strip()
    if heading.isdecimal() or heading == result.title:
        heading = ""
    prefix = " · ".join(x for x in (heading, result.title, label) if x)
    kind = "visual_uncertain" if result.uncertain else "visual"
    chunks = []

    def add(text, span):
        if len(text) > 6000:
            raise vision.VisionError("图表单行过长，请分区重试")
        chunks.append(ChunkDraft(text, section.locator, section.page, section.slide, kind, visual_id, span))

    for part in split_text(result.text, 900, 0):
        add(prefix + "\n" + part, label)
    lines, linked = [], set()
    for edge in result.edges:
        linked.update((edge.source, edge.target))
        condition = f"（{edge.condition}）" if edge.condition else ""
        lines.append(f"{edge.source} {condition}→ {edge.target}")
    lines.extend(n for n in result.nodes if n not in linked)
    for part in group_lines(lines, prefix, 900):
        add(part, label)
    start = 1
    rows = [" | ".join("无法辨认" if v is None else str(v).replace("\n", " ") for v in row)
            for row in result.rows]
    header = " | ".join(h.replace("\n", " ") for h in result.headers)
    for part in group_lines(rows, prefix + "\n" + header, 750):
        end = start + part.count("\n") - prefix.count("\n") - 2
        add(part, f"{label} · 数据行 {start}–{end}")
        start = end + 1
    return chunks


def _progress(doc_id, stats):
    with connect() as conn:
        conn.execute("UPDATE documents SET vision_stats=%s, updated_at=now() WHERE id=%s",
                     (Jsonb(stats), doc_id))


def _save(doc, ordinal, item, section, digest, result):
    key = f"visuals/{doc['id']}/{ordinal}.png"
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO document_visuals
               (document_id,ordinal,locator,page,slide,source_kind,object_key,digest,model,prompt_version,extraction)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (document_id,ordinal) DO UPDATE SET digest=excluded.digest,
                 model=excluded.model, extraction=excluded.extraction, prompt_version=excluded.prompt_version,
                 source_kind=excluded.source_kind, locator=excluded.locator, page=excluded.page, slide=excluded.slide
               RETURNING id""",
            (doc["id"], ordinal, section.locator, section.page, section.slide, item.kind, key, digest,
             doc["model"], vision.PROMPT_VERSION, Jsonb(result.model_dump())),
        ).fetchone()
    original = normalize_picture(item.original, resize=False) if item.original else item.png
    storage.put_document(key, original, "image/png")
    return row["id"]


def enrich(doc: dict, data: bytes, sections: list[ParsedSection]):
    settings = get_settings()
    if not settings.vision_enabled or not doc["model"]:
        raise DocumentParseError("请先配置视觉模型，或使用基础解析")
    stats = dict(calls=0, recognized=0, reused=0, decorative=0, issues=[], failed=0)
    with connect() as conn:
        rows = conn.execute(
            """SELECT DISTINCT ON (v.digest) v.digest,v.extraction FROM document_visuals v
               JOIN documents d ON d.id=v.document_id
               WHERE d.course_id=%s AND d.series_id=%s AND NOT d.deleting
                 AND v.prompt_version=%s AND v.model=%s
               ORDER BY v.digest, v.id DESC""", (doc["course_id"], doc["series_id"], vision.PROMPT_VERSION, doc["model"])
        ).fetchall()
    cache = {r["digest"]: vision.Extraction.model_validate(r["extraction"]) for r in rows
             if not r["extraction"].get("uncertain")}
    groups = defaultdict(list)
    with _lock:
        gate = _limits.setdefault(doc["owner_id"], threading.BoundedSemaphore(settings.vision_max_concurrency))
    budget_lock = threading.Lock()
    stopped = threading.Event()

    def recognize(item, context):
        def call(fn):
            with budget_lock:
                if stopped.is_set():
                    raise vision.VisionError("视觉服务配置异常，已停止请求")
                if stats["calls"] >= settings.vision_max_calls_per_document:
                    raise vision.VisionError("达到本次调用上限")
                stats["calls"] += 1
            return fn()

        with gate:
            for attempt in range(settings.vision_max_retries + 1):
                try:
                    return call(lambda: vision.recognize(doc, item.png, context))
                except vision.VisionError as exc:
                    if exc.fatal:
                        stopped.set()
                    if exc.coarse:
                        try:
                            return call(lambda: vision.recognize_coarse(doc, item.png, context))
                        except vision.VisionError as coarse_exc:
                            if coarse_exc.fatal:
                                stopped.set()
                            raise
                    if not exc.retry or attempt == settings.vision_max_retries:
                        raise
                    time.sleep(2**attempt)

    def issue(section, item, reason):
        stats["failed"] += 1
        if len(stats["issues"]) < 100:
            stats["issues"].append(f"{section.locator[:80]} {item.label} · {reason}")

    # Batch to bound memory, write successes in source order even on partial failure.
    work = enumerate(candidates(data, sections, doc["vision_mode"]), 1)
    with ThreadPoolExecutor(max_workers=settings.vision_max_concurrency) as pool:
        for batch in itertools.batched(work, settings.vision_max_concurrency):
            pending, planned = {}, []
            for ordinal, item in batch:
                section = sections[item.section]
                if item.error:
                    issue(section, item, item.error)
                    continue
                context = (section.layout or section.text).split("备注：", 1)[0][:1000]
                identity = (doc["base_url"], doc["model"], vision.PROMPT_VERSION, context)
                digest = hashlib.sha256(repr(identity).encode() + item.png).hexdigest()
                if digest not in cache and digest not in pending:
                    pending[digest] = pool.submit(recognize, item, context)
                planned.append((ordinal, item, section, digest))
            for ordinal, item, section, digest in planned:
                try:
                    if digest in cache:
                        result = cache[digest]
                        stats["reused"] += 1
                    else:
                        result = pending[digest].result()
                        cache[digest] = result
                    visual_id = _save(doc, ordinal, item, section, digest, result)
                    if result.type == "decorative":
                        stats["decorative"] += 1
                        continue
                    groups[item.section].extend(visual_chunks(section, result, visual_id, item.label))
                    stats["recognized"] += 1
                    if result.uncertain:
                        reason = ("结构化提取失败，已降级粗略转写" if result.uncertain == [vision.COARSE_UNCERTAIN]
                                  else "部分细节需核对原图")
                        issue(section, item, reason)
                except vision.VisionError as exc:
                    issue(section, item, str(exc))
            _progress(doc["id"], stats)

    drafts = []
    for i, section in enumerate(sections):
        if not (section.slide and section.text.strip() == str(section.slide)):
            drafts.extend(chunk_sections([section]))
        drafts.extend(groups[i])
    if not drafts and stats["issues"]:
        raise DocumentParseError(stats["issues"][0])
    return drafts, "partial" if stats["failed"] else "complete", stats
