"""Single-document processing logic, used by the Celery task in
``batches.tasks``. Kept out of ``tasks.py`` so it is unit-testable without
Celery and so the task body stays a thin orchestration shell (clean
architecture: tasks/views are delivery mechanisms, not where business rules
live).
"""
import logging
import uuid
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from batches.extraction import get_extraction_service
from batches.models import Document, Finding
from batches.services.batch_service import finalize_batch_status_if_done
from batches.storage import get_storage_backend

logger = logging.getLogger(__name__)


class DocumentAlreadyTerminal(Exception):
    """Raised when a (possibly duplicate) task delivery finds the document
    already COMPLETED or FAILED. The caller should treat this as a
    successful no-op, not an error."""


class DocumentBeingProcessedElsewhere(Exception):
    """Another worker currently holds this document (not stale). The
    caller should treat this as a successful no-op: whichever worker is
    actually doing the work will finish it."""


@dataclass
class ClaimedDocument:
    document: Document
    missing_variables: list[str]


def claim_document_for_processing(document_id: str) -> ClaimedDocument:
    """Atomically decide whether *this* task invocation should do the work.

    This is the primary defence against duplicate processing: Celery's
    at-least-once delivery (``acks_late``) means the same document can be
    handed to two workers (one that crashed after starting but before
    acking, and the retry/redelivery that follows). ``select_for_update``
    makes the read-check-write here atomic across both workers — only one
    of them observes status != PROCESSING/terminal and proceeds.
    """
    with transaction.atomic():
        document = Document.objects.select_for_update().get(id=document_id)

        if document.status == Document.Status.COMPLETED:
            raise DocumentAlreadyTerminal()

        if document.status == Document.Status.FAILED:
            raise DocumentAlreadyTerminal()

        if document.status == Document.Status.PROCESSING:
            # Could be a genuinely concurrent duplicate delivery (another
            # worker actively holds this document right now), or a stale
            # document a previous worker crashed on. Staleness past the
            # stuck-processing threshold is handled by the recovery sweep,
            # which resets status back to PENDING before re-dispatching —
            # see release_for_retry() below for the matching reset used on
            # Celery's own self.retry() redelivery, which is otherwise
            # indistinguishable from a genuine concurrent duplicate here.
            raise DocumentBeingProcessedElsewhere()

        document.status = Document.Status.PROCESSING
        document.attempt_count += 1
        document.processing_started_at = timezone.now()
        document.save(update_fields=["status", "attempt_count", "processing_started_at", "updated_at"])

    batch_variables: list[str] = document.batch.variables
    already_extracted = set(
        Finding.objects.filter(
            document=document, extraction_status=Finding.ExtractionStatus.SUCCESS
        ).values_list("variable_name", flat=True)
    )
    missing_variables = [v for v in batch_variables if v not in already_extracted]
    return ClaimedDocument(document=document, missing_variables=missing_variables)


def run_extraction(document: Document, variables: list[str]) -> None:
    """Call the extraction service and persist findings.

    Raises ``TransientExtractionError`` / ``PermanentExtractionError`` on
    failure — callers (the Celery task) decide retry policy. On success,
    marks the document COMPLETED and triggers batch finalization check.
    """
    if not variables:
        _mark_completed(document)
        return

    storage = get_storage_backend()
    with storage.open(document.storage_key) as fh:
        file_bytes = fh.read()

    extraction_service = get_extraction_service()
    results = extraction_service.extract(
        file_bytes=file_bytes, filename=document.original_filename, variables=variables
    )

    with transaction.atomic():
        for result in results:
            # update_or_create (keyed on the unique constraint) is the
            # idempotent write: if a previous, crashed attempt already
            # created this Finding, this safely overwrites it rather than
            # violating the unique constraint or creating a duplicate row.
            Finding.objects.update_or_create(
                document=document,
                variable_name=result.variable_name,
                defaults={
                    "extracted_value": result.value,
                    "extraction_status": Finding.ExtractionStatus.SUCCESS,
                },
            )
    _mark_completed(document)


def _mark_completed(document: Document) -> None:
    Document.objects.filter(id=document.id).update(
        status=Document.Status.COMPLETED, error_message="", updated_at=timezone.now()
    )
    logger.info("document_completed document_id=%s batch_id=%s", document.id, document.batch_id)
    finalize_batch_status_if_done(document.batch_id)


def release_for_retry(document_id: uuid.UUID) -> None:
    """Put a document back into PENDING after a transient extraction
    failure, before the task raises ``self.retry()``.

    Without this, the document stays PROCESSING (set by
    claim_document_for_processing above) for the whole backoff window.
    When Celery redelivers the retried task, it looks exactly like a
    second worker trying to claim an already-PROCESSING document —
    claim_document_for_processing can't tell "this is my own scheduled
    retry" from "a different worker already has this", so it raises
    DocumentBeingProcessedElsewhere and the task silently skips its own
    retry. The document then sits stuck until the (much slower) recovery
    sweep eventually notices. Resetting to PENDING here closes that gap:
    the redelivered attempt finds a claimable document and proceeds.
    attempt_count and processing_started_at are intentionally left alone —
    attempt_count must keep counting across retries (it's the durable
    retry-exhaustion cap, see tasks.py), and processing_started_at is only
    meaningful while status is PROCESSING.
    """
    Document.objects.filter(id=document_id, status=Document.Status.PROCESSING).update(
        status=Document.Status.PENDING, updated_at=timezone.now()
    )


def mark_document_failed_permanently(document_id: uuid.UUID, error_message: str) -> None:
    document = Document.objects.get(id=document_id)
    document.status = Document.Status.FAILED
    document.error_message = error_message[:2000]
    document.save(update_fields=["status", "error_message", "updated_at"])
    logger.error(
        "document_failed document_id=%s batch_id=%s error=%s",
        document.id,
        document.batch_id,
        error_message,
    )
    finalize_batch_status_if_done(document.batch_id)
