"""Recovery sweep for documents stuck in PENDING or PROCESSING.

Two failure windows this covers (see docs/design.md "Reliability" section
for the full discussion):

1. **Dispatch failure window.** A Document row commits, but the process
   crashes (or the broker is briefly unreachable) before the
   ``transaction.on_commit`` callback successfully calls
   ``task.delay(...)``. The document is committed as PENDING but no task
   is ever running for it.
2. **Worker-loss / stuck window.** A worker claims a document (status ->
   PROCESSING) and then crashes hard (OOM-killed, node lost) in a way that
   ``acks_late`` + ``reject_on_worker_lost`` doesn't catch (e.g. the broker
   connection itself is lost, or the crash happens inside a C extension
   that bypasses normal exception handling). The document is stuck at
   PROCESSING forever.

Both are handled the same way: anything past its threshold is reset to
PENDING (clearing the stale ``processing_started_at``) and re-enqueued.
Since the task body is idempotent (``document_service.claim_document_for_
processing`` + `update_or_create` on findings), redelivering it is always
safe — at worst it re-derives the same findings.
"""
import logging

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from batches.models import Document

logger = logging.getLogger(__name__)

def _max_attempts() -> int:
    return settings.CELERY_TASK_MAX_RETRIES + 2


def recover_stuck_documents() -> dict[str, int]:
    now = timezone.now()
    processing_cutoff = now - timezone.timedelta(minutes=settings.STUCK_PROCESSING_THRESHOLD_MINUTES)
    pending_cutoff = now - timezone.timedelta(minutes=settings.STUCK_PENDING_THRESHOLD_MINUTES)

    stuck_processing_ids = list(
        Document.objects.filter(
            status=Document.Status.PROCESSING, processing_started_at__lt=processing_cutoff
        ).values_list("id", flat=True)
    )
    stuck_pending_ids = list(
        Document.objects.filter(
            status=Document.Status.PENDING, created_at__lt=pending_cutoff
        ).values_list("id", flat=True)
    )

    requeued = 0
    permanently_failed = 0

    for document_id in stuck_processing_ids:
        outcome = _requeue_or_fail(document_id)
        if outcome == "requeued":
            requeued += 1
        elif outcome == "failed":
            permanently_failed += 1

    for document_id in stuck_pending_ids:
        if _requeue_pending(document_id):
            requeued += 1

    if requeued or permanently_failed:
        logger.warning(
            "recovery_sweep requeued=%s permanently_failed=%s", requeued, permanently_failed
        )
    return {"requeued": requeued, "permanently_failed": permanently_failed}


def _requeue_or_fail(document_id) -> str:
    from batches.tasks import process_document_task

    with transaction.atomic():
        document = Document.objects.select_for_update().get(id=document_id)
        if document.status != Document.Status.PROCESSING:
            return "skipped"  # it finished/failed normally between the query and the lock

        if document.attempt_count >= _max_attempts():
            document.status = Document.Status.FAILED
            document.error_message = "Exceeded maximum recovery attempts while stuck in PROCESSING."
            document.save(update_fields=["status", "error_message", "updated_at"])
            should_fail = True
        else:
            document.status = Document.Status.PENDING
            document.processing_started_at = None
            document.save(update_fields=["status", "processing_started_at", "updated_at"])
            should_fail = False

    if should_fail:
        from batches.services.batch_service import finalize_batch_status_if_done

        finalize_batch_status_if_done(document.batch_id)
        return "failed"

    transaction.on_commit(lambda: process_document_task.delay(document_id=str(document_id)))
    # In the (common, here) case we're not inside a request/task transaction
    # already, on_commit fires immediately since there is no outer atomic block.
    return "requeued"


def _requeue_pending(document_id) -> bool:
    from batches.tasks import process_document_task

    with transaction.atomic():
        document = Document.objects.select_for_update().get(id=document_id)
        if document.status != Document.Status.PENDING:
            return False

    transaction.on_commit(lambda: process_document_task.delay(document_id=str(document_id)))
    return True
