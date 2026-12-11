"""Domain exceptions + the DRF exception handler that maps them to HTTP responses.

Keeping domain errors as plain exception classes (rather than returning
``(False, "error string")`` tuples from services) lets the service layer
stay free of HTTP concerns, per the clean-architecture rule in AGENTS.md:
views/serializers are the only place that knows about status codes.
"""
import logging

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)


class DomainError(Exception):
    """Base class for all business-rule violations raised by the service layer."""

    http_status = status.HTTP_400_BAD_REQUEST
    default_detail = "Invalid request."

    def __init__(self, detail: str | None = None) -> None:
        self.detail = detail or self.default_detail
        super().__init__(self.detail)


class ZipValidationError(DomainError):
    default_detail = "The uploaded ZIP file failed validation."


class InvalidVariablesError(DomainError):
    default_detail = "The requested variables are invalid."


class ConcurrentReviewConflict(DomainError):
    http_status = status.HTTP_409_CONFLICT
    default_detail = "This finding was already reviewed by someone else."


class ResourceNotFound(DomainError):
    http_status = status.HTTP_404_NOT_FOUND
    default_detail = "Resource not found."


def api_exception_handler(exc, context):
    if isinstance(exc, DomainError):
        logger.warning("domain_error error=%s detail=%s", type(exc).__name__, exc.detail)
        return Response({"error": type(exc).__name__, "detail": exc.detail}, status=exc.http_status)

    response = drf_exception_handler(exc, context)
    if response is not None:
        return response

    logger.exception("unhandled_exception")
    return Response(
        {"error": "InternalServerError", "detail": "An unexpected error occurred."},
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
