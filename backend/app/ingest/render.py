"""Bounded rasterisation. PDFium is not thread safe, even across documents."""
import io
import threading
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from zipfile import ZipFile
from xml.etree import ElementTree

import pypdfium2 as pdfium
import rpptx
from PIL import Image, ImageOps
from pptx import Presentation
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn

from app.core.config import get_settings
from app.ingest.parsers import ParsedSection

_pdf_lock = threading.Lock()


@dataclass(frozen=True)
class Candidate:
    section: int
    label: str
    kind: str
    png: bytes = b""
    error: str = ""
    original: bytes = b""


def _png(image: Image.Image, *, resize=True) -> bytes:
    edge = get_settings().vision_image_max_edge
    if resize:
        image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    image.info.clear()
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def normalize_picture(data: bytes, *, resize=True) -> bytes:
    with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "GIF", "BMP", "WEBP", "TIFF")) as img:
        if img.width * img.height > 32_000_000:
            raise ValueError("图片过大")
        return _png(ImageOps.exif_transpose(img).convert("RGBA"), resize=resize)


@cache
def _slide_font() -> bytes:
    return files("pylopdf_fonts_zh_cn").joinpath("NotoSansSC-Regular.otf").read_bytes()


def _normalize_group(group):
    # Legacy decks use tiny local coordinates. Scale the child coordinate system
    # and direct children together so text margins don't swallow their labels.
    transform = group.find(qn("p:grpSpPr") + "/" + qn("a:xfrm"))
    if transform is None:
        return
    outer, inner = transform.find(qn("a:ext")), transform.find(qn("a:chExt"))
    if outer is None or inner is None:
        return
    children = group.xpath("./*/p:spPr/a:xfrm | ./*/p:grpSpPr/a:xfrm | ./*/p:xfrm")
    for axis in "xy":
        size = "c" + axis
        span = int(inner.get(size))
        if span <= 0 or int(outer.get(size)) < 2 * span:
            continue
        scale = int(outer.get(size)) / span
        offsets = transform.xpath("./a:chOff")
        lengths = [inner]
        for child in children:
            offsets.extend(child.xpath("./a:off"))
            lengths.extend(child.xpath("./a:ext"))
        for nodes, key in ((offsets, axis), (lengths, size)):
            for node in nodes:
                node.set(key, str(round(int(node.get(key)) * scale)))


def _validate_slides(data: bytes):
    with ZipFile(io.BytesIO(data)) as z:
        if any(name.lower().endswith("vbaproject.bin") for name in z.namelist()):
            raise ValueError("不转换含宏的文档")
        for name in z.namelist():
            if name.endswith(".rels"):
                for link in ElementTree.fromstring(z.read(name)):
                    if (link.get("TargetMode", "").lower() == "external"
                            and not link.get("Type", "").endswith("/hyperlink")):
                        raise ValueError("不渲染引用外部资源的文档")


class _Slides:
    """Retain masters and themes, expose one slide at a time to rpptx."""

    def __init__(self, data: bytes):
        _validate_slides(data)
        self.deck = Presentation(io.BytesIO(data))
        self.slides = list(self.deck.slides)
        self.first_number = int(self.deck._element.get("firstSlideNum", "1"))
        self.ids = self.deck._element.sldIdLst
        self.entries = list(self.ids)
        for entry in self.entries:
            self.deck.part.rels.pop(entry.rId)
            self.ids.remove(entry)

    def page(self, idx: int) -> rpptx.Presentation:
        slide = self.slides[idx]
        # Static rendering ignores animation schedules, including legacy invalid IDs.
        for timing in slide._element.xpath("./p:timing"):
            slide._element.remove(timing)
        for group in slide._element.xpath(".//p:grpSp"):
            _normalize_group(group)
        entry = self.entries[idx]
        entry.rId = self.deck.part.relate_to(slide.part, RT.SLIDE)
        self.ids.append(entry)
        self.deck._element.set("firstSlideNum", str(self.first_number + idx))
        copy = io.BytesIO()
        try:
            self.deck.save(copy)
        finally:
            self.ids.remove(entry)
            self.deck.part.rels.pop(entry.rId)
        return rpptx.Presentation.from_bytes(copy.getvalue())


def _slide(source: _Slides, idx: int) -> bytes | None:
    deck = source.page(idx)
    edge = get_settings().vision_image_max_edge
    dpi = edge * 914400 / max(deck.slide_width, deck.slide_height)
    png = deck.render_slide_to_png(0, dpi=dpi, fonts=[("Noto Sans SC", _slide_font())])
    if not png:
        raise ValueError("幻灯片渲染失败")
    with Image.open(io.BytesIO(png), formats=("PNG",)) as image:
        if image.convert("L").getextrema()[0] >= 250:
            return None
        return _png(image) if max(image.size) > edge else png


def _interesting(page, text: str, area: float) -> bool:
    if len(text.strip()) < 50:
        return True
    paths = 0
    for obj in page.get_objects():
        if obj.type == pdfium.raw.FPDF_PAGEOBJ_IMAGE:
            x0, y0, x1, y1 = obj.get_bounds()
            if abs((x1 - x0) * (y1 - y0)) > area * 0.01:
                return True
        if obj.type == pdfium.raw.FPDF_PAGEOBJ_PATH:
            paths += 1
            if paths >= 10:
                return True
    return False


def _page(doc, idx: int, section: ParsedSection, force: bool) -> bytes | None:
    settings = get_settings()
    with _pdf_lock:
        page = doc[idx]
        try:
            width, height = page.get_size()
            if not force and not _interesting(page, section.text, width * height):
                return None
            scale = min(settings.pdf_render_dpi / 72, settings.vision_image_max_edge / max(width, height))
            bitmap = page.render(scale=scale)
            try:
                img = bitmap.to_pil()
                if img.convert("L").getextrema()[0] >= 250:
                    return None
                return _png(img)
            finally:
                bitmap.close()
        finally:
            page.close()


def candidates(data: bytes, sections: list[ParsedSection], mode: str):
    """Only one page is rendered at a time, never hold a document of PNGs."""
    pdf = sections[0].page is not None
    slides = sections[0].slide is not None
    doc = None
    render_error = ""
    if pdf or slides and (mode == "full" or any(s.render_slide for s in sections)):
        try:
            if pdf:
                with _pdf_lock:
                    doc = pdfium.PdfDocument(data)
                    count = len(doc)
            else:
                doc = _Slides(data)
                count = len(doc.slides)
            if count != len(sections):
                render_error = "转换页数不一致，已停止整页识别"
        except Exception:
            render_error = "PDF 渲染失败" if pdf else "幻灯片解析失败"
    try:
        for idx, section in enumerate(sections):
            if pdf or slides and (mode == "full" or section.render_slide):
                try:
                    if render_error:
                        raise ValueError()
                    png = _slide(doc, idx) if slides else _page(doc, idx, section, mode == "full")
                    if png:
                        yield Candidate(idx, "整页", "page", png)
                    continue
                except Exception:
                    yield Candidate(idx, "整页", "page", error=render_error or "页面渲染失败")
            for n, image in enumerate(section.images, 1):
                try:
                    yield Candidate(idx, f"图 {n}", "image", normalize_picture(image), original=image)
                except Exception:
                    yield Candidate(idx, f"图 {n}", "image", error="图片无法解码")
    finally:
        if pdf and doc is not None:
            with _pdf_lock:
                doc.close()
