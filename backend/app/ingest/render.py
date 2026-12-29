"""Bounded rasterisation. PDFium is not thread safe, even across documents."""
import io
import os
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree

import pypdfium2 as pdfium
from PIL import Image, ImageOps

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


def office_path():
    configured = get_settings().libreoffice_path
    if configured:
        return configured
    local = Path(__file__).resolve().parents[3] / ".venv-tools.local/libreoffice/program/soffice.com"
    return shutil.which("soffice") or (str(local) if local.is_file() else None)


def convert_slides(data: bytes) -> bytes:
    executable = office_path()
    if not executable:
        raise ValueError("未安装 LibreOffice")
    with ZipFile(io.BytesIO(data)) as z:
        if any(name.lower().endswith("vbaproject.bin") for name in z.namelist()):
            raise ValueError("不转换含宏的文档")
        for name in z.namelist():
            if name.endswith(".rels"):
                for link in ElementTree.fromstring(z.read(name)):
                    if (link.get("TargetMode", "").lower() == "external"
                            and not link.get("Type", "").endswith("/hyperlink")):
                        raise ValueError("不渲染引用外部资源的文档")
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        source = root / "slides.pptx"
        source.write_bytes(data)
        profile = root / "profile"
        (profile / "user").mkdir(parents=True)
        (profile / "user/registrymodifications.xcu").write_text(
            '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
            '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
            '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>'
            '<prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop>'
            '</item></oor:items>', encoding="utf-8")
        subprocess.run([
            executable, f"-env:UserInstallation={profile.as_uri()}", "--headless", "--norestore",
            "--convert-to", 'pdf:impress_pdf_Export:{"ExportHiddenSlides":{"type":"boolean","value":"true"}}',
            "--outdir", str(root), str(source),
        ], timeout=120, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        return (root / "slides.pdf").read_bytes()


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
            source = data if pdf else convert_slides(data)
            with _pdf_lock:
                doc = pdfium.PdfDocument(source)
                if len(doc) != len(sections):
                    doc.close()
                    doc = None
                    render_error = "转换页数不一致，已停止整页识别"
        except Exception:
            render_error = "PDF 渲染失败" if pdf else "幻灯片转换失败，请检查 LibreOffice"
    try:
        for idx, section in enumerate(sections):
            if pdf or slides and (mode == "full" or section.render_slide):
                try:
                    if doc is None:
                        raise ValueError()
                    png = _page(doc, idx, section, slides or mode == "full")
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
        if doc is not None:
            with _pdf_lock:
                doc.close()
