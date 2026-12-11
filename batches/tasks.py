"""Celery tasks. Kept as a thin orchestration layer over
``batches.services`` — retry/backoff policy lives here because it's a
Celery concern, everything else is delegated.
"""
import logging

from celery import shared_task
from django.conf import settings
from django.db import OperationalError

from batches.extraction import PermanentExtractionError, TransientExtractionError
from batches.services import document_service, recovery_service

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    autoretry_for=(OperationalError,),
    retry_backoff=True,
    retry_backoff_max=30,
    retry_jitter=True,
    max_retries=3,
    acks_late=True,
    reject_on_worker_lost=True,
    soft_time_limit=settings.CELERY_TASK_SOFT_TIME_LIMIT,
    time_limit=settings.CELERY_TASK_TIME_LIMIT,
)
def process_document_task(self, *, document_id: str) -> None:
    """Extract every requested variable for one document and record findings.

    Idempotent and safe to run more than once for the same document (see
    ``document_service.claim_document_for_processing``): duplicate
    deliveries are the expected cost of ``acks_late`` at-least-once
    execution, not a bug to eliminate at the broker level.
    """
    try:
        claimed = document_service.claim_document_for_processing(document_id)
    except document_service.DocumentAlreadyTerminal:
        logger.info("process_document_task skip reason=already_terminal document_id=%s", document_id)
        return
    except document_service.DocumentBeingProcessedElsewhere:
        logger.info("process_document_task skip reason=in_progress_elsewhere document_id=%s", document_id)
        return

    attempt = claimed.document.attempt_count  # incremented by claim_document_for_processing above

    try:
        document_service.run_extraction(claimed.document, claimed.missing_variables)
    except TransientExtractionError as exc:
        logger.warning(
            "process_document_task transient_error document_id=%s attempt=%s error=%s",
            document_id,
            attempt,
            exc,
        )
        # Deliberately counted via Document.attempt_count (persisted in the
        # DB) rather than Celery's in-memory `self.request.retries`: the
        # latter resets to 0 whenever a document is re-dispatched as a
        # *fresh* task (e.g. by the stuck-document recovery sweep), which
        # would let a document retry forever across recovery cycles.
        # attempt_count survives that and gives a real, durable cap.
        if attempt > settings.CELERY_TASK_MAX_RETRIES:
            document_service.mark_document_failed_permanently(
                document_id, f"Exceeded max retries after transient errors: {exc}"
            )
            return
        # Hand the document back to PENDING before scheduling the retry:
        # otherwise it stays PROCESSING for the whole backoff window, and
        # the redelivered task's own claim attempt mistakes itself for a
        # different, still-running worker and skips (see
        # document_service.release_for_retry's docstring for the full
        # story — this was a real stuck-document bug, not a hypothetical).
        document_service.release_for_retry(document_id)
        # Exponential backoff with jitter, capped, matches the assignment's
        # explicit retry-policy requirement. `self.retry` (rather than
        # `autoretry_for`) is used here because we need the attempt-count
        # check above before deciding to give up, which `autoretry_for`
        # can't express.
        backoff = min(2**attempt, 60)
        raise self.retry(exc=exc, countdown=backoff, max_retries=settings.CELERY_TASK_MAX_RETRIES)
    except PermanentExtractionError as exc:
        logger.error("process_document_task permanent_error document_id=%s error=%s", document_id, exc)
        document_service.mark_document_failed_permanently(document_id, str(exc))
        return


@shared_task
def recover_stuck_documents() -> dict:
    """Celery Beat periodic task: see ``batches.services.recovery_service``."""
    return recovery_service.recover_stuck_documents()
