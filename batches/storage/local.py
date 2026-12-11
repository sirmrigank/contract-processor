import contextlib
import os
from pathlib import Path

from django.conf import settings

from .base import DocumentStorageBackend


class LocalDocumentStorage(DocumentStorageBackend):
    """Filesystem-backed storage under ``MEDIA_ROOT``.

    Intended for local development and for running the assignment via
    ``docker compose``. ``storage_key`` is treated as a relative path and is
    never derived from user input directly (see
    ``batches.services.zip_validation`` for where the key is generated), so
    there is no path-traversal risk here.
    """

    def __init__(self, root: str | None = None) -> None:
        self._root = Path(root or settings.MEDIA_ROOT)

    def _resolve(self, storage_key: str) -> Path:
        path = (self._root / storage_key).resolve()
        if self._root.resolve() not in path.parents and path != self._root.resolve():
            raise ValueError(f"storage_key escapes storage root: {storage_key!r}")
        return path

    def save(self, storage_key: str, content: bytes) -> None:
        path = self._resolve(storage_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        with open(tmp_path, "wb") as fh:
            fh.write(content)
        os.replace(tmp_path, path)  # atomic on the same filesystem

    @contextlib.contextmanager
    def open(self, storage_key: str):
        path = self._resolve(storage_key)
        fh = open(path, "rb")
        try:
            yield fh
        finally:
            fh.close()

    def delete(self, storage_key: str) -> None:
        path = self._resolve(storage_key)
        path.unlink(missing_ok=True)

    def exists(self, storage_key: str) -> bool:
        return self._resolve(storage_key).exists()
