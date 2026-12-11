"""ZIP archive validation.

The whole archive is validated *before* any document row or Celery task is
created (assignment requirement: "Validate the entire archive before
scheduling processing"). Validation only reads ZIP central-directory
metadata (`ZipFile.infolist()`) — it never decompresses entries — so a
1000-entry archive can be rejected in milliseconds without ever materialising
the (potentially huge, if it's a zip bomb) uncompressed content.
"""
import dataclasses
import stat
import zipfile
from pathlib import PurePosixPath
from typing import BinaryIO

from django.conf import settings

from batches.exceptions import ZipValidationError


@dataclasses.dataclass(frozen=True)
class ValidatedZipEntry:
    sequence: int
    original_filename: str
    size_bytes: int
    zip_member_name: str  # the raw name inside the archive, for zf.read()


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    unix_mode = info.external_attr >> 16
    return stat.S_ISLNK(unix_mode) if unix_mode else False


def _is_safe_member_name(name: str) -> bool:
    if not name or name.startswith("/") or name.startswith("\\"):
        return False
    # Reject backslashes outright: a ZIP created on Windows could smuggle a
    # traversal path that only becomes `..\..\etc` after normalisation.
    if "\\" in name:
        return False
    parts = PurePosixPath(name).parts
    if any(part == ".." for part in parts):
        return False
    return True


def validate_zip_archive(file_obj: BinaryIO) -> list[ValidatedZipEntry]:
    """Validate ``file_obj`` (a seekable binary stream) and return the list
    of file entries to process, in archive order.

    Raises ``ZipValidationError`` with a human-readable reason on any
    violation. Never partially validates: either the whole archive passes,
    or nothing is scheduled.
    """
    file_obj.seek(0)

    try:
        zf = zipfile.ZipFile(file_obj)
    except zipfile.BadZipFile as exc:
        raise ZipValidationError(f"Not a valid ZIP file: {exc}") from exc

    with zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise ZipValidationError(f"Corrupt ZIP entry detected: {bad_member!r}")

        infos = [info for info in zf.infolist() if not info.is_dir()]

        if not infos:
            raise ZipValidationError("The ZIP archive is empty (no files found).")

        if len(infos) > settings.MAX_DOCUMENTS_PER_BATCH:
            raise ZipValidationError(
                f"ZIP contains {len(infos)} documents, which exceeds the maximum of "
                f"{settings.MAX_DOCUMENTS_PER_BATCH}."
            )

        total_uncompressed = 0
        entries: list[ValidatedZipEntry] = []

        for sequence, info in enumerate(infos):
            name = info.filename

            if _is_symlink(info):
                raise ZipValidationError(f"Symlink entries are not allowed: {name!r}")

            if not _is_safe_member_name(name):
                raise ZipValidationError(f"Unsafe path in ZIP entry (path traversal?): {name!r}")

            suffix = PurePosixPath(name).suffix.lower()
            if suffix not in settings.ALLOWED_DOCUMENT_EXTENSIONS:
                raise ZipValidationError(
                    f"Unsupported file format {suffix!r} for {name!r}; allowed: "
                    f"{', '.join(settings.ALLOWED_DOCUMENT_EXTENSIONS)}"
                )

            if info.file_size > settings.MAX_DOCUMENT_SIZE_BYTES:
                raise ZipValidationError(
                    f"{name!r} is {info.file_size} bytes, which exceeds the per-document "
                    f"limit of {settings.MAX_DOCUMENT_SIZE_BYTES} bytes."
                )

            # Zip-bomb guard: a wildly disproportionate compression ratio on
            # any single entry is a stronger signal than the aggregate size
            # alone (an attacker can keep any one entry's absolute size
            # small while still claiming a huge declared file_size).
            if info.compress_size > 0:
                ratio = info.file_size / info.compress_size
                if ratio > settings.ZIP_MAX_COMPRESSION_RATIO:
                    raise ZipValidationError(
                        f"{name!r} has a suspicious compression ratio ({ratio:.0f}x); "
                        "rejecting as a probable zip bomb."
                    )
            elif info.file_size > 0:
                # compress_size == 0 but file_size > 0 is itself suspicious
                # metadata (e.g. a crafted central directory record).
                raise ZipValidationError(f"{name!r} has inconsistent size metadata.")

            total_uncompressed += info.file_size
            if total_uncompressed > settings.ZIP_MAX_UNCOMPRESSED_BYTES:
                raise ZipValidationError(
                    "Total uncompressed size of the archive exceeds the configured limit "
                    f"of {settings.ZIP_MAX_UNCOMPRESSED_BYTES} bytes."
                )

            entries.append(
                ValidatedZipEntry(
                    sequence=sequence,
                    original_filename=PurePosixPath(name).name,  # dedup-safe, no directories
                    size_bytes=info.file_size,
                    zip_member_name=name,
                )
            )

    return entries


def iter_entry_contents(file_obj: BinaryIO, entries: list[ValidatedZipEntry]):
    """Yield ``(entry, bytes)`` pairs, decompressing one entry at a time.

    Kept separate from validation so the two-pass design is explicit: pass
    1 (``validate_zip_archive``) only reads metadata; pass 2 (this
    generator) streams bytes, and is only ever invoked after pass 1 has
    fully succeeded for the whole archive.
    """
    file_obj.seek(0)
    with zipfile.ZipFile(file_obj) as zf:
        for entry in entries:
            yield entry, zf.read(entry.zip_member_name)
