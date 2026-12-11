import abc
from dataclasses import dataclass


@dataclass(frozen=True)
class ExtractedVariable:
    variable_name: str
    value: str


class ExtractionService(abc.ABC):
    """Interface for anything that can pull variable values out of a document.

    ``MockExtractionService`` (this package) is the only implementation
    today. A real OCR/LLM-backed provider implements the same interface and
    is swapped in via ``get_extraction_service()`` — callers
    (``batches.tasks``) never know which implementation is behind it.
    """

    @abc.abstractmethod
    def extract(self, *, file_bytes: bytes, filename: str, variables: list[str]) -> list[ExtractedVariable]:
        """Return one ``ExtractedVariable`` per requested variable.

        Must raise ``TransientExtractionError`` for retryable failures and
        ``PermanentExtractionError`` for non-retryable ones — never a bare
        exception, since the Celery task relies on this distinction to
        decide whether to retry.
        """
