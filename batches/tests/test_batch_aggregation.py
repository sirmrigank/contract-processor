import pytest

from batches.models import Batch, Document
from batches.services import batch_service
from batches.tests.factories import create_batch_with_document

pytestmark = pytest.mark.django_db


def test_batch_completes_when_all_documents_succeed():
    batch, document = create_batch_with_document()
    document.status = Document.Status.COMPLETED
    document.save(update_fields=["status"])

    batch_service.finalize_batch_status_if_done(batch.id)

    batch.refresh_from_db()
    assert batch.status == Batch.Status.COMPLETED


def test_batch_completes_with_errors_when_any_document_fails():
    batch, document = create_batch_with_document()
    document.status = Document.Status.FAILED
    document.save(update_fields=["status"])

    batch_service.finalize_batch_status_if_done(batch.id)

    batch.refresh_from_db()
    assert batch.status == Batch.Status.COMPLETED_WITH_ERRORS


def test_batch_stays_processing_while_any_document_unfinished():
    batch, document = create_batch_with_document()
    # one document, still pending
    batch_service.finalize_batch_status_if_done(batch.id)

    batch.refresh_from_db()
    assert batch.status == Batch.Status.PROCESSING


def test_finalize_is_idempotent_and_terminal_status_never_flaps():
    batch, document = create_batch_with_document()
    document.status = Document.Status.COMPLETED
    document.save(update_fields=["status"])
    batch_service.finalize_batch_status_if_done(batch.id)
    batch.refresh_from_db()
    assert batch.status == Batch.Status.COMPLETED

    # Calling it again (e.g. a second worker racing on the same batch)
    # must not change anything.
    batch_service.finalize_batch_status_if_done(batch.id)
    batch.refresh_from_db()
    assert batch.status == Batch.Status.COMPLETED


def test_document_status_counts_reflect_mixed_states():
    batch, document = create_batch_with_document()
    counts = batch_service.get_document_status_counts(batch)
    assert counts[Document.Status.PENDING] == 1
    assert counts[Document.Status.COMPLETED] == 0


def test_annotate_document_counts_matches_group_by_counts():
    batch, document = create_batch_with_document()
    document.status = Document.Status.COMPLETED
    document.save(update_fields=["status"])

    annotated = batch_service.annotate_document_counts(Batch.objects.filter(id=batch.id)).get()
    counts = batch_service.get_document_status_counts(batch)

    assert annotated.completed_documents == counts[Document.Status.COMPLETED]
    assert annotated.pending_documents == counts[Document.Status.PENDING]
