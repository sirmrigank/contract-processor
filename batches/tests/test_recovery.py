from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from batches.models import Document
from batches.services import recovery_service
from batches.tests.factories import create_batch_with_document

pytestmark = pytest.mark.django_db


def test_stuck_processing_document_is_requeued(settings, django_capture_on_commit_callbacks):
    settings.STUCK_PROCESSING_THRESHOLD_MINUTES = 15
    _, document = create_batch_with_document()
    document.status = Document.Status.PROCESSING
    document.processing_started_at = timezone.now() - timedelta(minutes=30)
    document.save(update_fields=["status", "processing_started_at"])

    with patch("batches.tasks.process_document_task.delay") as mock_delay:
        with django_capture_on_commit_callbacks(execute=True):
            result = recovery_service.recover_stuck_documents()

    document.refresh_from_db()
    assert document.status == Document.Status.PENDING
    assert document.processing_started_at is None
    assert result["requeued"] == 1
    mock_delay.assert_called_once_with(document_id=str(document.id))


def test_fresh_processing_document_is_left_alone(settings):
    settings.STUCK_PROCESSING_THRESHOLD_MINUTES = 15
    _, document = create_batch_with_document()
    document.status = Document.Status.PROCESSING
    document.processing_started_at = timezone.now() - timedelta(minutes=1)
    document.save(update_fields=["status", "processing_started_at"])

    with patch("batches.tasks.process_document_task.delay") as mock_delay:
        result = recovery_service.recover_stuck_documents()

    document.refresh_from_db()
    assert document.status == Document.Status.PROCESSING
    assert result["requeued"] == 0
    mock_delay.assert_not_called()


def test_document_stuck_beyond_max_attempts_is_permanently_failed(settings):
    settings.STUCK_PROCESSING_THRESHOLD_MINUTES = 15
    settings.CELERY_TASK_MAX_RETRIES = 2
    _, document = create_batch_with_document()
    document.status = Document.Status.PROCESSING
    document.processing_started_at = timezone.now() - timedelta(minutes=30)
    document.attempt_count = 10  # already far beyond max_attempts
    document.save(update_fields=["status", "processing_started_at", "attempt_count"])

    result = recovery_service.recover_stuck_documents()

    document.refresh_from_db()
    assert document.status == Document.Status.FAILED
    assert "Exceeded maximum recovery attempts" in document.error_message
    assert result["permanently_failed"] == 1


def test_stuck_pending_document_is_requeued_dispatch_failure_window(settings, django_capture_on_commit_callbacks):
    settings.STUCK_PENDING_THRESHOLD_MINUTES = 5
    _, document = create_batch_with_document()
    Document.objects.filter(id=document.id).update(created_at=timezone.now() - timedelta(minutes=10))

    with patch("batches.tasks.process_document_task.delay") as mock_delay:
        with django_capture_on_commit_callbacks(execute=True):
            result = recovery_service.recover_stuck_documents()

    assert result["requeued"] == 1
    mock_delay.assert_called_once_with(document_id=str(document.id))


def test_recently_created_pending_document_is_not_requeued(settings):
    settings.STUCK_PENDING_THRESHOLD_MINUTES = 5
    _, document = create_batch_with_document()

    with patch("batches.tasks.process_document_task.delay") as mock_delay:
        result = recovery_service.recover_stuck_documents()

    assert result["requeued"] == 0
    mock_delay.assert_not_called()
