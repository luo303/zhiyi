import hashlib

import pytest

from app.adapters.storage.objects import UploadTooLarge, stage_file


class RecordingReader:
    def __init__(self, data: bytes, *, fail_after: int | None = None):
        self._data = data
        self._offset = 0
        self.requests: list[int] = []
        self._fail_after = fail_after
        self._reads = 0

    def read(self, size: int) -> bytes:
        self.requests.append(size)
        if self._fail_after is not None and self._reads >= self._fail_after:
            raise OSError("simulated source read failure")
        self._reads += 1
        chunk = self._data[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk


def _files(directory):
    return [path for path in directory.rglob("*") if path.is_file()]


def test_stage_file_streams_in_bounded_chunks_and_cleans_up(tmp_path):
    data = ("课程资料内容-" * 500).encode("utf-8")
    reader = RecordingReader(data)
    staging = tmp_path / "staging"
    staged = stage_file(reader, temp_dir=staging, max_bytes=len(data), chunk_size=64)
    assert staged.size_bytes == len(data)
    assert staged.sha256 == hashlib.sha256(data).hexdigest()
    assert staged.path.read_bytes() == data
    assert staged.path.parent == staging
    assert reader.requests and max(reader.requests) == 64
    assert _files(staging) == [staged.path]
    staged.cleanup()
    assert _files(staging) == []
    staged.cleanup()


def test_stage_file_cleans_temp_when_limit_exceeded_or_reader_fails(tmp_path):
    staging = tmp_path / "staging"
    reader = RecordingReader(b"x" * 101)
    with pytest.raises(UploadTooLarge):
        stage_file(reader, temp_dir=staging, max_bytes=100, chunk_size=16)
    assert reader.requests and max(reader.requests) == 16
    assert _files(staging) == []

    failing = RecordingReader(b"x" * 50, fail_after=1)
    with pytest.raises(OSError):
        stage_file(failing, temp_dir=staging, max_bytes=100, chunk_size=8)
    assert failing.requests and max(failing.requests) == 8
    assert _files(staging) == []


def test_stage_file_handles_empty_and_invalid_inputs(tmp_path):
    staging = tmp_path / "staging"
    staged = stage_file(RecordingReader(b""), temp_dir=staging, max_bytes=10, chunk_size=4)
    assert staged.size_bytes == 0
    assert staged.sha256 == hashlib.sha256(b"").hexdigest()
    assert staged.path.exists()
    staged.cleanup()
    for bad_size in (0, 2 * 1024 * 1024):
        with pytest.raises(ValueError):
            stage_file(RecordingReader(b"a"), temp_dir=staging, max_bytes=10, chunk_size=bad_size)
    with pytest.raises(ValueError):
        stage_file(RecordingReader(b"a"), temp_dir=staging, max_bytes=0, chunk_size=4)
    assert _files(staging) == []
