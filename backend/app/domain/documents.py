"""Pure document upload and version lifecycle rules (no framework or SDK imports)."""

from __future__ import annotations

import codecs
import re
import zipfile
import zlib
from enum import StrEnum
from pathlib import Path
from uuid import UUID


class DocumentVersionState(StrEnum):
    UPLOADING = "UPLOADING"
    QUEUED = "QUEUED"
    PARSING = "PARSING"
    CHUNKING = "CHUNKING"
    EMBEDDING = "EMBEDDING"
    INDEXING = "INDEXING"
    READY = "READY"
    ACTIVE = "ACTIVE"
    RETIRING = "RETIRING"
    ARCHIVED = "ARCHIVED"
    FAILED = "FAILED"


ALLOWED_TRANSITIONS: dict[DocumentVersionState, frozenset[DocumentVersionState]] = {
    DocumentVersionState.UPLOADING: frozenset(
        {
            DocumentVersionState.QUEUED,
            DocumentVersionState.FAILED,
            DocumentVersionState.ARCHIVED,
        }
    ),
    DocumentVersionState.QUEUED: frozenset(
        {
            DocumentVersionState.PARSING,
            DocumentVersionState.FAILED,
            DocumentVersionState.ARCHIVED,
        }
    ),
    DocumentVersionState.PARSING: frozenset(
        {
            DocumentVersionState.CHUNKING,
            DocumentVersionState.FAILED,
            DocumentVersionState.ARCHIVED,
        }
    ),
    DocumentVersionState.CHUNKING: frozenset(
        {
            DocumentVersionState.EMBEDDING,
            DocumentVersionState.FAILED,
            DocumentVersionState.ARCHIVED,
        }
    ),
    DocumentVersionState.EMBEDDING: frozenset(
        {
            DocumentVersionState.INDEXING,
            DocumentVersionState.FAILED,
            DocumentVersionState.ARCHIVED,
        }
    ),
    DocumentVersionState.INDEXING: frozenset(
        {
            DocumentVersionState.READY,
            DocumentVersionState.FAILED,
            DocumentVersionState.ARCHIVED,
        }
    ),
    DocumentVersionState.READY: frozenset(
        {
            DocumentVersionState.ACTIVE,
            DocumentVersionState.FAILED,
            DocumentVersionState.ARCHIVED,
        }
    ),
    DocumentVersionState.ACTIVE: frozenset(
        {DocumentVersionState.RETIRING, DocumentVersionState.ARCHIVED}
    ),
    DocumentVersionState.RETIRING: frozenset({DocumentVersionState.ARCHIVED}),
    DocumentVersionState.FAILED: frozenset(
        {DocumentVersionState.QUEUED, DocumentVersionState.ARCHIVED}
    ),
    DocumentVersionState.ARCHIVED: frozenset(),
}

UNFINISHED_STATES: frozenset[DocumentVersionState] = frozenset(
    {
        DocumentVersionState.UPLOADING,
        DocumentVersionState.QUEUED,
        DocumentVersionState.PARSING,
        DocumentVersionState.CHUNKING,
        DocumentVersionState.EMBEDDING,
        DocumentVersionState.INDEXING,
        DocumentVersionState.READY,
    }
)


class DocumentRuleError(ValueError):
    """A stable, user-safe document rule failure code."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def ensure_transition(
    current: DocumentVersionState, target: DocumentVersionState
) -> DocumentVersionState:
    current = DocumentVersionState(current)
    target = DocumentVersionState(target)
    if target not in ALLOWED_TRANSITIONS[current]:
        raise DocumentRuleError("INVALID_STATE_TRANSITION")
    return target


def validate_file_count(count: int, max_files: int) -> None:
    if (
        not isinstance(max_files, int)
        or isinstance(max_files, bool)
        or max_files < 1
        or not isinstance(count, int)
        or isinstance(count, bool)
    ):
        raise DocumentRuleError("VALIDATION_ERROR")
    if count < 1:
        raise DocumentRuleError("VALIDATION_ERROR")
    if count > max_files:
        raise DocumentRuleError("TOO_MANY_FILES")


DEFAULT_TITLE = "未命名资料"
MAX_TITLE_LENGTH = 255

DOCUMENT_FORMATS: dict[str, dict[str, object]] = {
    "pdf": {
        "extensions": (".pdf",),
        "media_types": ("application/pdf",),
        "canonical_media_type": "application/pdf",
    },
    "docx": {
        "extensions": (".docx",),
        "media_types": (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        "canonical_media_type": (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ),
    },
    "pptx": {
        "extensions": (".pptx",),
        "media_types": (
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ),
        "canonical_media_type": (
            "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        ),
    },
    "md": {
        "extensions": (".md", ".markdown"),
        "media_types": ("text/markdown", "text/x-markdown", "text/plain"),
        "canonical_media_type": "text/markdown",
    },
}

_OFFICE_REQUIRED = {
    "docx": ("word/document.xml", b"wordprocessingml.document.main+xml"),
    "pptx": ("ppt/presentation.xml", b"presentationml.presentation.main+xml"),
}
_OLE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")
MAX_ARCHIVE_ENTRIES = 4096
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
MAX_OFFICE_CONTENT_TYPES_BYTES = 1024 * 1024
PDF_SCAN_CHUNK_BYTES = 128 * 1024
MARKDOWN_CHUNK_BYTES = 1024 * 1024
_SAFE_EXTENSION = re.compile(r"^[a-z0-9]{1,12}$")


def sanitize_filename(filename: object) -> str:
    """Display-only basename; never used as an object key."""
    if not isinstance(filename, str):
        return DEFAULT_TITLE
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ord(ch) >= 32 and ord(ch) != 127).strip()
    if not name:
        return DEFAULT_TITLE
    return name[:MAX_TITLE_LENGTH]


def classify_upload(
    filename: str | None, declared_media_type: str | None
) -> tuple[str, str, str]:
    """Return (sanitized display filename, canonical extension, canonical media type)."""
    title = sanitize_filename(filename)
    suffix = Path(title).suffix.lower()
    if not suffix:
        raise DocumentRuleError("UNSUPPORTED_MEDIA_TYPE")
    extension = None
    for candidate, spec in DOCUMENT_FORMATS.items():
        if suffix in spec["extensions"]:  # type: ignore[operator]
            extension = candidate
            break
    if extension is None:
        raise DocumentRuleError("UNSUPPORTED_MEDIA_TYPE")
    media = (declared_media_type or "").split(";", 1)[0].strip().lower()
    spec = DOCUMENT_FORMATS[extension]
    if media not in spec["media_types"]:  # type: ignore[operator]
        raise DocumentRuleError("UNSUPPORTED_MEDIA_TYPE")
    return title, extension, str(spec["canonical_media_type"])


def _validate_pdf(path: Path) -> None:
    with path.open("rb") as handle:
        if handle.read(5) != b"%PDF-":
            raise DocumentRuleError("INVALID_FILE_SIGNATURE")
        handle.seek(0)
        overlap = b""
        while chunk := handle.read(PDF_SCAN_CHUNK_BYTES):
            window = overlap + chunk
            if b"/Encrypt" in window:
                raise DocumentRuleError("ENCRYPTED_DOCUMENT")
            overlap = window[-8:]


def _validate_office(path: Path, extension: str) -> None:
    with path.open("rb") as handle:
        head = handle.read(8)
    if head == _OLE_MAGIC:
        raise DocumentRuleError("ENCRYPTED_DOCUMENT")
    main_part, content_marker = _OFFICE_REQUIRED[extension]
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ARCHIVE_ENTRIES:
                raise DocumentRuleError("INVALID_FILE_SIGNATURE")
            if sum(info.file_size for info in infos) > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                raise DocumentRuleError("INVALID_FILE_SIGNATURE")
            if any(info.flag_bits & 0x1 for info in infos):
                raise DocumentRuleError("ENCRYPTED_DOCUMENT")
            names = {info.filename for info in infos}
            if "[Content_Types].xml" not in names or main_part not in names:
                raise DocumentRuleError("INVALID_FILE_SIGNATURE")
            content_info = next(
                info for info in infos if info.filename == "[Content_Types].xml"
            )
            if content_info.file_size > MAX_OFFICE_CONTENT_TYPES_BYTES:
                raise DocumentRuleError("INVALID_FILE_SIGNATURE")
            content_types = archive.read("[Content_Types].xml")
    except DocumentRuleError:
        raise
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        OSError,
        EOFError,
        KeyError,
        RuntimeError,
        ValueError,
        zlib.error,
    ):
        raise DocumentRuleError("INVALID_FILE_SIGNATURE") from None
    if content_marker not in content_types:
        raise DocumentRuleError("INVALID_FILE_SIGNATURE")


def _validate_markdown(path: Path) -> None:
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    has_text = False
    with path.open("rb") as handle:
        while chunk := handle.read(MARKDOWN_CHUNK_BYTES):
            if b"\x00" in chunk:
                raise DocumentRuleError("INVALID_FILE_SIGNATURE")
            try:
                text = decoder.decode(chunk)
            except UnicodeDecodeError:
                raise DocumentRuleError("INVALID_FILE_SIGNATURE") from None
            if not has_text and any(
                not char.isspace() and char != "\ufeff" for char in text
            ):
                has_text = True
        try:
            tail = decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            raise DocumentRuleError("INVALID_FILE_SIGNATURE") from None
        if any(not char.isspace() and char != "\ufeff" for char in tail):
            has_text = True
    if not has_text:
        raise DocumentRuleError("EMPTY_DOCUMENT")


def validate_document_signature(path: Path, extension: str) -> None:
    """Check real file magic/structure for the canonical extension."""
    if extension not in DOCUMENT_FORMATS:
        raise DocumentRuleError("UNSUPPORTED_MEDIA_TYPE")
    if path.stat().st_size == 0:
        raise DocumentRuleError("EMPTY_DOCUMENT")
    if extension == "pdf":
        _validate_pdf(path)
    elif extension in {"docx", "pptx"}:
        _validate_office(path, extension)
    else:
        _validate_markdown(path)


def build_object_key(
    owner_id: UUID,
    course_id: UUID,
    document_id: UUID,
    version_id: UUID,
    extension: str,
) -> str:
    if extension not in DOCUMENT_FORMATS or not _SAFE_EXTENSION.fullmatch(extension):
        raise DocumentRuleError("UNSUPPORTED_MEDIA_TYPE")
    return (
        f"users/{owner_id}/courses/{course_id}/documents/{document_id}"
        f"/versions/{version_id}/source.{extension}"
    )


def object_key_matches(
    key: object,
    *,
    owner_id: UUID,
    course_id: UUID,
    document_id: UUID,
    version_id: UUID,
) -> bool:
    if not isinstance(key, str) or not 1 <= len(key) <= 512:
        return False
    prefix = (
        f"users/{owner_id}/courses/{course_id}/documents/{document_id}"
        f"/versions/{version_id}/source."
    )
    if not key.startswith(prefix):
        return False
    extension = key[len(prefix) :]
    return extension in DOCUMENT_FORMATS and bool(_SAFE_EXTENSION.fullmatch(extension))
