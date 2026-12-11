"""Batch creation and aggregation.

Batch creation order is deliberate:

1. Validate variables and the whole ZIP (pure, no side effects).
2. Write every document's bytes to the storage backend under a
   collision-free ``storage_key`` — still outside any DB transaction.
3. In a single DB transaction, create the ``Batch`` and all ``Document``
   rows (bulk_create), then flip the batch to PROCESSING.
4. Register ``transaction.on_commit`` callbacks that enqueue one Celery
   task per document.

Writing files *before* the DB transaction means a DB failure after step 2
can leave orphaned files on disk (acceptable: they are inert, keyed by
UUID, and never referenced by anything — see docs/known_limitations.md).
The alternative — writing files after the DB commit — is worse: it can
leave a committed Document row pointing at a file that was never written,
which a worker would then fail to open. We also never dispatch a task
before the row that describes it is committed (`transaction.on_commit`),
which is the other half of avoiding "doc exists in DB but nothing is ever
enqueued for it" vs "task starts for a document that isn't there yet".

The dispatch window this still leaves open — DB commit succeeds, but the
process crashes before `on_commit` callbacks run / before Celery accepts
the task — is covered by `recovery_service.recover_stuck_documents`
picking up documents that have sat in PENDING past a short threshold.
"""
import logging
import re
import uuid
from typing import BinaryIO

from django.db import transaction
from django.db.models import Case, Count, IntegerField, QuerySet, When

from batches.exceptions import InvalidVariablesError, ZipValidationError
from batches.models import Batch, Document, Finding
from batches.services.zip_validation import iter_entry_contents, validate_zip_archive
from batches.storage import get_storage_backend

logger = logging.getLogger(__name__)

_VARIABLE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,99}$")
MAX_VARIABLES = 50


def validate_variables(raw_variables) -> list[str]:
    if not isinstance(raw_variables, list) or not raw_variables:
        raise InvalidVariablesError("`variables` must be a non-empty list of strings.")
    if len(raw_variables) > MAX_VARIABLES:
        raise InvalidVariablesError(f"At most {MAX_VARIABLES} variables are allowed per batch.")

    cleaned: list[str] = []
    seen = set()
    for item in raw_variables:
        if not isinstance(item, str):
            raise InvalidVariablesError(f"Variable names must be strings, got {item!r}.")
        name = item.strip()
        if not _VARIABLE_NAME_RE.match(name):
            raise InvalidVariablesError(
                f"Invalid variable name {item!r}; use letters, numbers and underscores, "
                "starting with a letter."
            )
        if name in seen:
            raise InvalidVariablesError(f"Duplicate variable name: {name!r}")
        seen.add(name)
        cleaned.append(name)
    return cleaned


def create_batch_from_upload(
    *,
    zip_file: BinaryIO,
    raw_variables,
    zip_filename: str,
    created_by: str = "",
) -> Batch:
    variables = validate_variables(raw_variables)

    entries = validate_zip_archive(zip_file)  # raises ZipValidationError on any problem

    storage = get_storage_backend()
    storage_keys: dict[int, str] = {}
    try:
        for entry, content in iter_entry_contents(zip_file, entries):
            storage_key = f"uploads/{uuid.uuid4()}{_suffix_of(entry.original_filename)}"
            storage.save(storage_key, content)
            storage_keys[entry.sequence] = storage_key
    except OSError as exc:
        # Best-effort cleanup of whatever we already wrote for this upload.
        for key in storage_keys.values():
            storage.delete(key)
        raise ZipValidationError(f"Failed to persist uploaded documents: {exc}") from exc

    with transaction.atomic():
        batch = Batch.objects.create(
            variables=variables,
            zip_filename=zip_filename,
            total_documents=len(entries),
            created_by=created_by,
            status=Batch.Status.PENDING,
        )

        documents = [
            Document(
                batch=batch,
                sequence=entry.sequence,
                original_filename=entry.original_filename,
                storage_key=storage_keys[entry.sequence],
                size_bytes=entry.size_bytes,
                status=Document.Status.PENDING,
            )
            for entry in entries
        ]
        Document.objects.bulk_create(documents)

        batch.status = Batch.Status.PROCESSING
        batch.save(update_fields=["status", "updated_at"])

        document_ids = [str(doc.id) for doc in documents]
        transaction.on_commit(lambda: _dispatch_processing_tasks(document_ids))

    logger.info(
        "batch_created batch_id=%s documents=%s variables=%s",
        batch.id,
        len(documents),
        ",".join(variables),
    )
    return batch


def _suffix_of(filename: str) -> str:
    idx = filename.rfind(".")
    return filename[idx:] if idx != -1 else ""


def _dispatch_processing_tasks(document_ids: list[str]) -> None:
    from batches.tasks import process_document_task  # local import avoids circular import

    for document_id in document_ids:
        process_document_task.delay(document_id=document_id)


def get_document_status_counts(batch: Batch) -> dict[str, int]:
    rows = (
        Document.objects.filter(batch=batch)
        .values("status")
        .annotate(count=Count("id"))
    )
    counts = {choice: 0 for choice in Document.Status.values}
    for row in rows:
        counts[row["status"]] = row["count"]
    return counts


def get_finding_status_counts(batch: Batch) -> dict[str, int]:
    rows = (
        Finding.objects.filter(document__batch=batch)
        .values("review_status")
        .annotate(count=Count("id"))
    )
    counts = {choice: 0 for choice in Finding.ReviewStatus.values}
    total = 0
    for row in rows:
        counts[row["review_status"]] = row["count"]
        total += row["count"]
    counts["total"] = total
    return counts


def finalize_batch_status_if_done(batch_id: uuid.UUID) -> None:
    """Re-check whether every document in a batch has reached a terminal
    state and, if so, set the batch's final status.

    Called from the tail end of every document-processing task (success or
    permanent failure). Multiple workers can race to call this for the same
    batch when the last few documents finish within milliseconds of each
    other — ``select_for_update()`` on the batch row serializes exactly
    that race: whichever worker gets the lock first recomputes the
    document-status aggregate and decides the final status; the second
    worker then sees the batch is already terminal (or re-derives the same
    answer) and makes an idempotent no-op update. No other code path
    mutates ``Batch.status`` away from a terminal state, so this can never
    flap.
    """
    with transaction.atomic():
        try:
            batch = Batch.objects.select_for_update().get(id=batch_id)
        except Batch.DoesNotExist:  # pragma: no cover - defensive
            logger.warning("finalize_batch_status_if_done missing batch_id=%s", batch_id)
            return

        if batch.status in (Batch.Status.COMPLETED, Batch.Status.COMPLETED_WITH_ERRORS):
            return

        counts = get_document_status_counts(batch)
        unfinished = counts[Document.Status.PENDING] + counts[Document.Status.PROCESSING]
        if unfinished > 0:
            return

        new_status = (
            Batch.Status.COMPLETED_WITH_ERRORS
            if counts[Document.Status.FAILED] > 0
            else Batch.Status.COMPLETED
        )
        batch.status = new_status
        batch.save(update_fields=["status", "updated_at"])
        logger.info("batch_finalized batch_id=%s status=%s counts=%s", batch.id, new_status, counts)


def list_batches() -> QuerySet[Batch]:
    return annotate_document_counts(Batch.objects.all()).order_by("-created_at")


def annotate_document_counts(queryset: QuerySet[Batch]) -> QuerySet[Batch]:
    """Attach per-status document counts to every row of ``queryset`` in a
    single query (conditional aggregation), so listing N batches costs one
    query total instead of N+1 separate ``get_document_status_counts``
    calls — the latter is fine for a single batch detail view, but would
    not scale to a paginated list.
    """

    def _count(status: str):
        return Count(Case(When(documents__status=status, then=1), output_field=IntegerField()))

    return queryset.annotate(
        pending_documents=_count(Document.Status.PENDING),
        processing_documents=_count(Document.Status.PROCESSING),
        completed_documents=_count(Document.Status.COMPLETED),
        failed_documents=_count(Document.Status.FAILED),
    )
