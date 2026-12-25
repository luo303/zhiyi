from collections.abc import Iterator
import io
import zipfile
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient


WORD_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
PRESENTATION_MAIN = (
    "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
)


class DocumentBuilders:
    """Synthetic minimal documents shared by T05 unit and integration tests."""

    @staticmethod
    def pdf(text: bytes = b"ZhiYi PDF sample") -> bytes:
        return b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n% " + text + b"\n%%EOF\n"

    @staticmethod
    def encrypted_pdf() -> bytes:
        return (
            b"%PDF-1.7\n1 0 obj << /Filter /Standard >> endobj\ntrailer << /Encrypt 2 0 R >>\n%%EOF\n"
        )

    @staticmethod
    def markdown(text: str = "# 测试资料\n\n这是课程笔记。\n") -> bytes:
        return text.encode("utf-8")

    @staticmethod
    def zip_bytes(entries: dict[str, bytes]) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, content in entries.items():
                archive.writestr(name, content)
        return buffer.getvalue()

    @classmethod
    def docx(cls, *, with_main: bool = True, content_type: str = WORD_MAIN) -> bytes:
        entries = {
            "[Content_Types].xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                f'<Override PartName="/word/document.xml" ContentType="{content_type}"/>'
                "</Types>"
            ).encode(),
            "_rels/.rels": b'<?xml version="1.0"?><Relationships/>',
        }
        if with_main:
            entries["word/document.xml"] = (
                '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
                'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>测试文档</w:t></w:r></w:p>'
                "</w:body></w:document>"
            ).encode()
        return cls.zip_bytes(entries)

    @classmethod
    def pptx(cls, *, with_main: bool = True, content_type: str = PRESENTATION_MAIN) -> bytes:
        entries = {
            "[Content_Types].xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                f'<Override PartName="/ppt/presentation.xml" ContentType="{content_type}"/>'
                "</Types>"
            ).encode(),
            "_rels/.rels": b'<?xml version="1.0"?><Relationships/>',
        }
        if with_main:
            entries["ppt/presentation.xml"] = (
                '<?xml version="1.0"?><p:presentation xmlns:p="http://schemas.openxmlformats.org/'
                'presentationml/2006/main"><p:sldIdLst/></p:presentation>'
            ).encode()
        return cls.zip_bytes(entries)

    @staticmethod
    def encrypted_office() -> bytes:
        return bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 64

    @staticmethod
    def zip_with_encrypted_entry() -> bytes:
        data = bytearray(DocumentBuilders.docx())
        local = data.find(b"PK\x03\x04")
        assert local >= 0
        data[local + 6 : local + 8] = (0x0001).to_bytes(2, "little")
        central = data.find(b"PK\x01\x02")
        assert central >= 0
        data[central + 8 : central + 10] = (0x0001).to_bytes(2, "little")
        return bytes(data)

    @staticmethod
    def zip_bomb() -> bytes:
        data = bytearray(DocumentBuilders.docx())
        central = data.find(b"PK\x01\x02")
        assert central >= 0
        data[central + 24 : central + 28] = (0x7FFFFFFF).to_bytes(4, "little")
        return bytes(data)


@pytest.fixture
def document_builders() -> DocumentBuilders:
    return DocumentBuilders()


@pytest.fixture
def settings_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    values = {
        "APP_ENV": "test",
        "CURSOR_HMAC_SECRET": "test-only-cursor-secret-with-32-bytes",
        "MODEL_CREDENTIAL_MASTER_KEY": "test-only-model-master-key-32-bytes",
        "SILICONFLOW_API_KEY": "test-only-embedding-key",
        "POSTGRES_PASSWORD": "test-only-not-a-real-password",
        "ELASTICSEARCH_PASSWORD": "test-only-not-a-real-password",
        "MINIO_ACCESS_KEY": "test-only-access-key",
        "MINIO_SECRET_KEY": "test-only-not-a-real-password",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("ALLOW_PRIVATE_MODEL_ENDPOINTS", raising=False)
    return values


@pytest.fixture
def client(settings_env: dict[str, str]) -> Iterator[TestClient]:
    from app.main import create_app

    with TestClient(create_app(), raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture
def owner_id():
    return uuid4()
