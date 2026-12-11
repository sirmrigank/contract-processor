class ExtractionError(Exception):
    """Base class for extraction failures."""


class TransientExtractionError(ExtractionError):
    """Retryable: timeouts, rate limits, transient provider errors."""


class PermanentExtractionError(ExtractionError):
    """Not retryable: corrupt/unreadable document, unsupported content."""
