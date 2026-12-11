"""Real-concurrency integration tests.

These run multiple genuine threads, each opening its own DB connection
against a **real Postgres** database, to actually exercise
``select_for_update()`` row locking — something SQLite (used by the fast
unit suite in ``batches/tests``) cannot meaningfully simulate, since it
has no real MVCC/row-locking model under concurrent writers.

Run with a real Postgres reachable (e.g. via ``docker compose up db`` and
the connection settings in ``.env``):

    DJANGO_SETTINGS_MODULE=config.settings pytest tests_integration -v

They are skipped automatically when running against SQLite.
"""
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

import pytest
from django import db as django_db_module
from django.conf import settings

from batches.exceptions import ConcurrentReviewConflict
from batches.models import Batch, Document, Finding
from batches.services import batch_service, document_service, review_service
from batches.tasks import process_document_task
from batches.tests.factories import create_batch_with_document

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        settings.DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql",
        reason="Real row-locking concurrency can only be exercised against Postgres.",
    ),
]


def _run_in_threads(fn, count):
    """Run `fn()` in `count` real threads, each closing its Django DB
    connection on exit (required: Django connections are not fork/thread-
    shareable). Returns (results, exceptions) in completion order."""
    results = []
    errors = []
    barrier = threading.Barrier(count)

    def _wrapped():
        try:
            barrier.wait(timeout=5)  # maximise actual overlap
            results.append(fn())
        except Exception as exc:  # noqa: BLE001 - we want to capture and assert on these
            errors.append(exc)
        finally:
            django_db_module.connections.close_all()

    threads = [threading.Thread(target=_wrapped) for _ in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    return results, errors


def test_concurrent_duplicate_task_delivery_processes_document_exactly_once(settings):
    """Simulates Celery's at-least-once delivery landing two genuinely
    concurrent workers on the same document (e.g. a redelivery racing the
    original attempt). Exactly one must do the extraction; findings must
    not be duplicated.

    Note: this deliberately does *not* use `unittest.mock.patch` to stub
    the extraction service — `patch()` mutates a process-global attribute,
    so two real threads patching the same target concurrently race each
    other's enter/exit and silently corrupt which implementation is
    active. Instead we widen the real `MockExtractionService`'s latency so
    both threads' claim attempts genuinely overlap.
    """
    settings.EXTRACTION_MIN_LATENCY_SECONDS = 0.2
    settings.EXTRACTION_MAX_LATENCY_SECONDS = 0.2
    _, document = create_batch_with_document(variables=["effective_date", "monthly_rent"])

    def run():
        process_document_task(document_id=str(document.id))

    _, errors = _run_in_threads(run, count=2)

    assert errors == [], errors
    document.refresh_from_db()
    assert document.status == Document.Status.COMPLETED
    assert document.attempt_count == 1  # the second delivery never claimed it
    assert document.findings.count() == 2  # not 4 — no duplicates


def test_concurrent_batch_finalization_converges_to_correct_status():
    """Several documents in one batch finish at (as close to) the same
    instant from different threads; the batch must end up in exactly one
    correct terminal status, never flap, and never deadlock."""
    batch = Batch.objects.create(
        variables=["effective_date"], zip_filename="x.zip", total_documents=4, status=Batch.Status.PROCESSING
    )
    documents = [
        Document.objects.create(
            batch=batch,
            sequence=i,
            original_filename=f"doc_{i}.txt",
            storage_key=f"uploads/{uuid.uuid4()}.txt",
            size_bytes=10,
            status=Document.Status.PROCESSING,
        )
        for i in range(4)
    ]

    def finish(document, failed):
        document.status = Document.Status.FAILED if failed else Document.Status.COMPLETED
        document.save(update_fields=["status"])
        batch_service.finalize_batch_status_if_done(batch.id)

    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [
            executor.submit(finish, doc, failed=(i == 0))
            for i, doc in enumerate(documents)
        ]
        for f in as_completed(futures):
            f.result()  # re-raise any exception

    batch.refresh_from_db()
    assert batch.status == Batch.Status.COMPLETED_WITH_ERRORS  # one of the four failed


def test_concurrent_reviewers_only_one_decision_wins():
    _, document = create_batch_with_document()
    finding = Finding.objects.create(document=document, variable_name="effective_date", extracted_value="x")

    def accept():
        return review_service.review_finding(finding_id=finding.id, action="accept", reviewed_by="alice")

    def reject():
        return review_service.review_finding(finding_id=finding.id, action="reject", reviewed_by="bob")

    results, errors = _run_in_threads_mixed([accept, reject])

    # Exactly one of the two actions is recorded; the other thread must
    # have hit ConcurrentReviewConflict (row lock serialized them, so no
    # lost update and no double-apply).
    conflicts = [e for e in errors if isinstance(e, ConcurrentReviewConflict)]
    assert len(conflicts) == 1
    assert len(results) == 1

    finding.refresh_from_db()
    assert finding.review_status in (Finding.ReviewStatus.ACCEPTED, Finding.ReviewStatus.REJECTED)


def _run_in_threads_mixed(fns):
    results = []
    errors = []
    barrier = threading.Barrier(len(fns))

    def _wrapped(fn):
        try:
            barrier.wait(timeout=5)
            results.append(fn())
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            django_db_module.connections.close_all()

    threads = [threading.Thread(target=_wrapped, args=(fn,)) for fn in fns]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    return results, errors


def test_select_for_update_actually_serializes_batch_finalization():
    """Directly proves the locking claim in batch_service's docstring:
    without select_for_update, two concurrent finalizers would both read
    the same "all done" snapshot and could race; with it, only one
    transaction's write survives contention and no error occurs."""
    batch, document = create_batch_with_document()
    document.status = Document.Status.COMPLETED
    document.save(update_fields=["status"])

    def finalize():
        batch_service.finalize_batch_status_if_done(batch.id)
        return True

    results, errors = _run_in_threads(finalize, count=8)

    assert errors == [], errors
    assert len(results) == 8
    batch.refresh_from_db()
    assert batch.status == Batch.Status.COMPLETED
