import io
import zipfile

import pytest

from batches.exceptions import ZipValidationError
from batches.services.zip_validation import validate_zip_archive
from conftest import make_zip_bytes


def _as_stream(content: bytes) -> io.BytesIO:
    return io.BytesIO(content)


def test_valid_zip_passes():
    data = make_zip_bytes({"a.txt": "hello", "b.pdf": b"%PDF-1.4 fake"})
    entries = validate_zip_archive(_as_stream(data))
    assert len(entries) == 2
    assert {e.original_filename for e in entries} == {"a.txt", "b.pdf"}


def test_not_a_zip_file_is_rejected():
    with pytest.raises(ZipValidationError, match="Not a valid ZIP"):
        validate_zip_archive(_as_stream(b"this is definitely not a zip"))


def test_empty_zip_is_rejected():
    data = make_zip_bytes({})
    with pytest.raises(ZipValidationError, match="empty"):
        validate_zip_archive(_as_stream(data))


def test_too_many_documents_is_rejected(settings):
    settings.MAX_DOCUMENTS_PER_BATCH = 3
    data = make_zip_bytes({f"doc_{i}.txt": "x" for i in range(5)})
    with pytest.raises(ZipValidationError, match="exceeds the maximum"):
        validate_zip_archive(_as_stream(data))


def test_document_exceeding_size_limit_is_rejected(settings):
    settings.MAX_DOCUMENT_SIZE_BYTES = 10
    data = make_zip_bytes({"big.txt": "x" * 1000})
    with pytest.raises(ZipValidationError, match="exceeds the per-document limit"):
        validate_zip_archive(_as_stream(data))


@pytest.mark.parametrize(
    "bad_name",
    [
        "../../etc/passwd",
        "/etc/passwd",
        "a/../../b.txt",
        "..\\..\\windows\\system32\\evil.txt",
    ],
)
def test_path_traversal_is_rejected(bad_name):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(bad_name, "x")
    buf.seek(0)
    with pytest.raises(ZipValidationError, match="Unsafe path|Unsupported file format"):
        validate_zip_archive(buf)


def test_unsupported_extension_is_rejected():
    data = make_zip_bytes({"malware.exe": "x"})
    with pytest.raises(ZipValidationError, match="Unsupported file format"):
        validate_zip_archive(_as_stream(data))


def test_zip_bomb_compression_ratio_is_rejected(settings):
    settings.ZIP_MAX_COMPRESSION_RATIO = 50
    settings.MAX_DOCUMENT_SIZE_BYTES = 100 * 1024 * 1024
    # Highly compressible content -> huge ratio of uncompressed:compressed size.
    data = make_zip_bytes({"bomb.txt": "0" * (50 * 1024 * 1024)})
    with pytest.raises(ZipValidationError, match="compression ratio"):
        validate_zip_archive(_as_stream(data))


def test_total_uncompressed_size_limit_is_rejected(settings):
    settings.ZIP_MAX_UNCOMPRESSED_BYTES = 100
    settings.ZIP_MAX_COMPRESSION_RATIO = 10_000_000
    data = make_zip_bytes({"a.txt": "x" * 60, "b.txt": "y" * 60})
    with pytest.raises(ZipValidationError, match="Total uncompressed size"):
        validate_zip_archive(_as_stream(data))


def test_duplicate_filenames_are_allowed_and_ordered():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("same.txt", "first")
        zf.writestr("same.txt", "second")
    buf.seek(0)
    entries = validate_zip_archive(buf)
    assert [e.sequence for e in entries] == [0, 1]
    assert [e.original_filename for e in entries] == ["same.txt", "same.txt"]
