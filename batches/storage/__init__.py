from django.conf import settings

from .base import DocumentStorageBackend
from .local import LocalDocumentStorage

_BACKENDS = {
    "local": LocalDocumentStorage,
}


def get_storage_backend() -> DocumentStorageBackend:
    """Factory returning the configured storage backend.

    Swapping to S3 (or any other object store) later means adding one
    class implementing ``DocumentStorageBackend`` and registering it here —
    nothing in ``batches.services`` or ``batches.tasks`` needs to change,
    since they only ever talk to the interface.
    """
    backend_name = settings.STORAGE_BACKEND
    try:
        backend_cls = _BACKENDS[backend_name]
    except KeyError as exc:
        raise ValueError(
            f"Unknown STORAGE_BACKEND={backend_name!r}; available: {list(_BACKENDS)}"
        ) from exc
    return backend_cls()


__all__ = ["DocumentStorageBackend", "get_storage_backend"]
