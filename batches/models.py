"""Domain models: Batch, Document, Finding.

Design notes (see docs/design.md for the full write-up):

* Batch/document counters are **not** stored as mutable integer columns.
  Earlier drafts kept ``pending_count`` / ``completed_count`` style fields on
  ``Batch`` and incremented them from the worker, but that reintroduces the
  exact race-condition class the assignment warns about: two workers
  finishing documents from the same batch concurrently both read-modify-
  write the same counter row, and under REPEATABLE READ/READ COMMITTED you
  either lose updates or serialize every document completion on a single
  row. Instead, counts are computed on read via ``GROUP BY status`` queries
  (see ``batches.services.batch_service.get_batch_aggregates``). Batches are
  capped at 1,000 documents, so this aggregation is cheap and always
  correct — there is no counter to corrupt.
* ``Batch.status`` (the single mutable field on Batch that matters for
  correctness) *is* updated concurrently by multiple workers finishing the
  last few documents of a batch at the same time. That transition is
  protected with ``select_for_update()`` in
  ``batch_service.finalize_batch_status_if_done`` — see that function for
  the locking discussion.
"""
import uuid

from django.db import models


class TimestampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Batch(TimestampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        COMPLETED_WITH_ERRORS = "completed_with_errors", "Completed with errors"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(
        max_length=32, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    variables = models.JSONField(
        help_text="Ordered list of variable names to extract from every document."
    )
    zip_filename = models.CharField(max_length=255)
    total_documents = models.PositiveIntegerField(
        help_text="Snapshot of document count at upload time; immutable after creation."
    )
    created_by = models.CharField(max_length=150, blank=True, default="")
    error_message = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "created_at"]),
        ]

    def __str__(self) -> str:  # pragma: no cover - cosmetic
        return f"Batch({self.id}, {self.status})"


class Document(TimestampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name="documents")
    # Position of this file within the uploaded ZIP. Combined with
    # `original_filename` this lets duplicate filenames inside one ZIP
    # coexist safely without colliding on disk or in the DB.
    sequence = models.PositiveIntegerField()
    original_filename = models.CharField(max_length=255)
    # Opaque, collision-free key used by the storage backend
    # (`batches/storage`) to locate the file's bytes. Never derived from
    # user-supplied filenames.
    storage_key = models.CharField(max_length=512, unique=True)
    size_bytes = models.PositiveIntegerField()
    status = models.CharField(
        max_length=32, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    attempt_count = models.PositiveIntegerField(default=0)
    error_message = models.TextField(blank=True, default="")
    processing_started_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["sequence"]
        constraints = [
            models.UniqueConstraint(
                fields=["batch", "sequence"], name="uniq_document_batch_sequence"
            ),
        ]
        indexes = [
            models.Index(fields=["batch", "status"]),
            # Used by the stuck-document recovery sweep.
            models.Index(fields=["status", "processing_started_at"]),
            models.Index(fields=["status", "created_at"]),
        ]

    def __str__(self) -> str:  # pragma: no cover - cosmetic
        return f"Document({self.id}, {self.original_filename}, {self.status})"


class Finding(TimestampedModel):
    class ExtractionStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"

    class ReviewStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="findings")
    variable_name = models.CharField(max_length=100)
    extracted_value = models.TextField(null=True, blank=True)
    extraction_status = models.CharField(
        max_length=16,
        choices=ExtractionStatus.choices,
        default=ExtractionStatus.PENDING,
        db_index=True,
    )
    review_status = models.CharField(
        max_length=16,
        choices=ReviewStatus.choices,
        default=ReviewStatus.PENDING,
        db_index=True,
    )
    reviewed_by = models.CharField(max_length=150, blank=True, default="")
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["variable_name"]
        constraints = [
            # The final guard against duplicate findings: even if a
            # document's Celery task runs twice concurrently (duplicate
            # delivery, retry racing a slow first attempt), the database
            # itself refuses the second INSERT for the same
            # (document, variable_name) pair. Application code uses
            # get_or_create() first as the fast path, but this constraint
            # is what actually guarantees uniqueness under concurrency.
            models.UniqueConstraint(
                fields=["document", "variable_name"], name="uniq_finding_document_variable"
            ),
        ]
        indexes = [
            models.Index(fields=["document", "review_status"]),
        ]

    def __str__(self) -> str:  # pragma: no cover - cosmetic
        return f"Finding({self.document_id}, {self.variable_name}={self.extracted_value!r})"
