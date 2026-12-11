import abc
from contextlib import AbstractContextManager


class DocumentStorageBackend(abc.ABC):
    """Storage abstraction for document bytes.

    Kept intentionally tiny (save / open / delete) so a future S3 (or GCS,
    Azure Blob, ...) backend is a drop-in: the rest of the application only
    ever depends on this interface, never on `open()`/`Path` directly.
    """

    @abc.abstractmethod
    def save(self, storage_key: str, content: bytes) -> None:
        """Persist ``content`` under ``storage_key``. Must be idempotent:
        saving the same key twice with the same bytes is a no-op error-wise.
        """

    @abc.abstractmethod
    def open(self, storage_key: str) -> AbstractContextManager:
        """Return a context manager yielding a readable binary file-like object."""

    @abc.abstractmethod
    def delete(self, storage_key: str) -> None:
        """Remove the object. Must not raise if it is already absent."""

    @abc.abstractmethod
    def exists(self, storage_key: str) -> bool:
        ...
