from pathlib import Path

import pytest

from app.domain.documents import DocumentRuleError, validate_document_signature


def _write(tmp_path: Path, name: str, content: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(content)
    return path


def test_valid_minimal_formats_pass_signature_checks(tmp_path, document_builders):
    assert validate_document_signature(_write(tmp_path, "a.pdf", document_builders.pdf()), "pdf") is None
    assert validate_document_signature(_write(tmp_path, "a.docx", document_builders.docx()), "docx") is None
    assert validate_document_signature(_write(tmp_path, "a.pptx", document_builders.pptx()), "pptx") is None
    assert validate_document_signature(
        _write(tmp_path, "a.md", document_builders.markdown("你好\n\n- 列表\n")), "md"
    ) is None


def test_pdf_requires_real_header_and_rejects_encrypted(tmp_path, document_builders):
    with pytest.raises(DocumentRuleError) as error:
        validate_document_signature(_write(tmp_path, "fake.pdf", b"not really a pdf"), "pdf")
    assert error.value.code == "INVALID_FILE_SIGNATURE"
    with pytest.raises(DocumentRuleError) as error:
        validate_document_signature(
            _write(tmp_path, "enc.pdf", document_builders.encrypted_pdf()), "pdf"
        )
    assert error.value.code == "ENCRYPTED_DOCUMENT"


def test_office_files_require_zip_container_and_required_parts(tmp_path, document_builders):
    for extension in ("docx", "pptx"):
        with pytest.raises(DocumentRuleError) as error:
            validate_document_signature(
                _write(tmp_path, f"bad.{extension}", b"plain garbage"), extension
            )
        assert error.value.code == "INVALID_FILE_SIGNATURE"

    with pytest.raises(DocumentRuleError) as error:
        validate_document_signature(
            _write(tmp_path, "missing.docx", document_builders.docx(with_main=False)), "docx"
        )
    assert error.value.code == "INVALID_FILE_SIGNATURE"

    with pytest.raises(DocumentRuleError) as error:
        validate_document_signature(
            _write(tmp_path, "missing.pptx", document_builders.pptx(with_main=False)), "pptx"
        )
    assert error.value.code == "INVALID_FILE_SIGNATURE"

    with pytest.raises(DocumentRuleError) as error:
        validate_document_signature(
            _write(tmp_path, "mismatch.docx", document_builders.docx(content_type="application/xml")),
            "docx",
        )
    assert error.value.code == "INVALID_FILE_SIGNATURE"

    with pytest.raises(DocumentRuleError) as error:
        validate_document_signature(
            _write(tmp_path, "mismatch.pptx", document_builders.pptx(content_type="application/xml")),
            "pptx",
        )
    assert error.value.code == "INVALID_FILE_SIGNATURE"

    # A valid PPTX payload is not accepted when the server believed the extension was DOCX.
    with pytest.raises(DocumentRuleError) as error:
        validate_document_signature(
            _write(tmp_path, "swapped.docx", document_builders.pptx()), "docx"
        )
    assert error.value.code == "INVALID_FILE_SIGNATURE"


def test_office_files_reject_encrypted_or_legacy_ole_and_encrypted_zip_entries(
    tmp_path, document_builders
):
    for extension in ("docx", "pptx"):
        with pytest.raises(DocumentRuleError) as error:
            validate_document_signature(
                _write(tmp_path, f"ole.{extension}", document_builders.encrypted_office()), extension
            )
        assert error.value.code == "ENCRYPTED_DOCUMENT"

    with pytest.raises(DocumentRuleError) as error:
        validate_document_signature(
            _write(tmp_path, "flag.docx", document_builders.zip_with_encrypted_entry()), "docx"
        )
    assert error.value.code == "ENCRYPTED_DOCUMENT"


def test_office_archives_reject_decompression_bombs(tmp_path, document_builders):
    with pytest.raises(DocumentRuleError) as error:
        validate_document_signature(
            _write(tmp_path, "bomb.docx", document_builders.zip_bomb()), "docx"
        )
    assert error.value.code == "INVALID_FILE_SIGNATURE"


def test_markdown_requires_nonempty_utf8_text(tmp_path, document_builders):
    with pytest.raises(DocumentRuleError) as error:
        validate_document_signature(_write(tmp_path, "empty.md", b""), "md")
    assert error.value.code == "EMPTY_DOCUMENT"

    with pytest.raises(DocumentRuleError) as error:
        validate_document_signature(_write(tmp_path, "blank.md", b" \n\t\r\n"), "md")
    assert error.value.code == "EMPTY_DOCUMENT"

    with pytest.raises(DocumentRuleError) as error:
        validate_document_signature(_write(tmp_path, "latin.md", b"\xff\xfe\x00bad"), "md")
    assert error.value.code == "INVALID_FILE_SIGNATURE"

    with pytest.raises(DocumentRuleError) as error:
        validate_document_signature(_write(tmp_path, "binary.md", b"text\x00with nul"), "md")
    assert error.value.code == "INVALID_FILE_SIGNATURE"


def test_signature_checker_is_read_only_and_bounded(tmp_path, document_builders):
    path = _write(tmp_path, "a.md", document_builders.markdown())
    before = path.read_bytes()
    validate_document_signature(path, "md")
    assert path.read_bytes() == before
