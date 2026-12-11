from unittest.mock import patch

import pytest
from celery.exceptions import Retry

from batches.extraction import ExtractedVariable, PermanentExtractionError, TransientExtractionError
from batches.models import Document, Finding
from batches.services import document_service
from batches.tasks import process_document_task
from batches.tests.factories import create_batch_with_document

pytestmark = pytest.mark.django_db


def test_successful_extraction_creates_findings_and_completes_document():
    batch, document = create_batch_with_document(variables=["effective_date", "monthly_rent"])

    process_document_task(document_id=str(document.id))

    document.refresh_from_db()
    assert document.status == Document.Status.COMPLETED
    findings = list(document.findings.all())
    assert {f.variable_name for f in findings} == {"effective_date", "monthly_rent"}
    assert all(f.extraction_status == Finding.ExtractionStatus.SUCCESS for f in findings)
    assert all(f.extracted_value for f in findings)

    batch.refresh_from_db()
    assert batch.status == batch.Status.COMPLETED


def test_permanent_extraction_failure_marks_document_failed_without_retry():
    _, document = create_batch_with_document()

    with patch(
        "batches.services.document_service.get_extraction_service"
    ) as mock_get_service:
        mock_get_service.return_value.extract.side_effect = PermanentExtractionError("corrupt file")
        process_document_task(document_id=str(document.id))

    document.refresh_from_db()
    assert document.status == Document.Status.FAILED
    assert "corrupt file" in document.error_message
    assert document.findings.count() == 0


def test_transient_extraction_failure_retries_with_backoff():
    _, document = create_batch_with_document()

    with patch(
        "batches.services.document_service.get_extraction_service"
    ) as mock_get_service:
        mock_get_service.return_value.extract.side_effect = TransientExtractionError("timeout")
        # self.retry() raises `Retry` under a real worker; called directly
        # (no active Celery request context, as here), Celery instead
        # re-raises the original exception — either way, the task does not
        # swallow the error, which is what we're checking.
        with pytest.raises((Retry, TransientExtractionError)):
            process_document_task(document_id=str(document.id))

    document.refresh_from_db()
    # Released back to PENDING, not left at PROCESSING: a real stuck-
    # document bug existed here where leaving it at PROCESSING made the
    # retry's own redelivery mistake itself for a different worker (via
    # claim_document_for_processing's "already PROCESSING" check) and
    # skip — see document_service.release_for_retry.
    assert document.status == Document.Status.PENDING
    assert document.attempt_count == 1


def test_transient_failure_retry_can_actually_reclaim_the_document():
    """Regression test for the stuck-retry bug: after release_for_retry,
    a redelivered attempt must be able to claim the document again,
    not skip it as DocumentBeingProcessedElsewhere."""
    _, document = create_batch_with_document(variables=["effective_date"])

    with patch("batches.services.document_service.get_extraction_service") as mock_get_service:
        mock_get_service.return_value.extract.side_effect = TransientExtractionError("timeout")
        with pytest.raises((Retry, TransientExtractionError)):
            process_document_task(document_id=str(document.id))

    # Second delivery of the (conceptually) same retried task.
    process_document_task(document_id=str(document.id))

    document.refresh_from_db()
    assert document.status == Document.Status.COMPLETED
    assert document.attempt_count == 2


def test_transient_failures_exhausting_retries_marks_document_permanently_failed(settings):
    settings.CELERY_TASK_MAX_RETRIES = 2
    _, document = create_batch_with_document()
    # Simulate this being the (CELERY_TASK_MAX_RETRIES + 1)-th attempt:
    # claim_document_for_processing increments attempt_count by one more
    # when the task runs below.
    document.attempt_count = settings.CELERY_TASK_MAX_RETRIES
    document.save(update_fields=["attempt_count"])

    with patch(
        "batches.services.document_service.get_extraction_service"
    ) as mock_get_service:
        mock_get_service.return_value.extract.side_effect = TransientExtractionError("timeout")
        process_document_task(document_id=str(document.id))

    document.refresh_from_db()
    assert document.status == Document.Status.FAILED
    assert "Exceeded max retries" in document.error_message


def test_duplicate_task_execution_does_not_duplicate_findings():
    """Simulates Celery's at-least-once delivery: the same document task
    body runs twice (e.g. the first delivery's ack was lost). The second
    run must be a safe no-op, not duplicate findings or re-bill extraction."""
    _, document = create_batch_with_document(variables=["effective_date"])

    process_document_task(document_id=str(document.id))
    document.refresh_from_db()
    assert document.status == Document.Status.COMPLETED
    assert document.findings.count() == 1

    # Second delivery of the "same" task for an already-completed document.
    process_document_task(document_id=str(document.id))

    document.refresh_from_db()
    assert document.status == Document.Status.COMPLETED
    assert document.findings.count() == 1  # unchanged, not duplicated


def test_claim_rejects_concurrent_duplicate_while_in_progress():
    _, document = create_batch_with_document()
    document.status = Document.Status.PROCESSING
    document.save(update_fields=["status"])

    with pytest.raises(document_service.DocumentBeingProcessedElsewhere):
        document_service.claim_document_for_processing(str(document.id))


def test_finding_unique_constraint_prevents_duplicate_rows_even_on_direct_insert():
    """Belt-and-suspenders: the DB constraint itself (not just
    get_or_create/update_or_create application logic) rejects a second
    row for the same (document, variable_name)."""
    from django.db import IntegrityError

    _, document = create_batch_with_document()
    Finding.objects.create(document=document, variable_name="effective_date", extracted_value="x")

    with pytest.raises(IntegrityError):
        Finding.objects.create(document=document, variable_name="effective_date", extracted_value="y")


def test_run_extraction_only_calls_provider_for_missing_variables():
    """Resumability: if some variables already have a SUCCESS finding
    (e.g. from a prior partial run before a crash), re-running extraction
    only asks the provider for the remaining ones."""
    _, document = create_batch_with_document(variables=["effective_date", "monthly_rent"])
    Finding.objects.create(
        document=document,
        variable_name="effective_date",
        extracted_value="2026-01-01",
        extraction_status=Finding.ExtractionStatus.SUCCESS,
    )

    claimed = document_service.claim_document_for_processing(str(document.id))
    assert claimed.missing_variables == ["monthly_rent"]

    with patch("batches.services.document_service.get_extraction_service") as mock_get_service:
        mock_get_service.return_value.extract.return_value = [
            ExtractedVariable(variable_name="monthly_rent", value="30000")
        ]
        document_service.run_extraction(claimed.document, claimed.missing_variables)

    mock_get_service.return_value.extract.assert_called_once()
    _, kwargs = mock_get_service.return_value.extract.call_args
    assert kwargs["variables"] == ["monthly_rent"]
    assert document.findings.count() == 2
