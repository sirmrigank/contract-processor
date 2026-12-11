import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from batches.models import Batch, Document, Finding

pytestmark = pytest.mark.django_db


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def _upload(api_client, django_capture_on_commit_callbacks):
    """POST a ZIP upload, running any `transaction.on_commit` callbacks
    (i.e. the Celery task dispatch) immediately rather than leaving them
    queued on pytest-django's wrapping test transaction, which otherwise
    never actually commits — see batch_service.create_batch_from_upload.
    """

    def _do_upload(client, zip_bytes, variables, filename="batch.zip"):
        upload = SimpleUploadedFile(filename, zip_bytes, content_type="application/zip")
        with django_capture_on_commit_callbacks(execute=True):
            response = client.post(
                "/api/batches/",
                data={"zip_file": upload, "variables": json.dumps(variables)},
                format="multipart",
            )
        return response

    return _do_upload


def test_successful_zip_upload_creates_batch_and_documents(api_client, sample_zip_bytes, _upload):
    response = _upload(api_client, sample_zip_bytes, ["effective_date", "monthly_rent"])

    assert response.status_code == 201, response.data
    body = response.data
    assert body["total_documents"] == 2
    # The HTTP response itself reflects only what's true at commit time
    # (upload accepted, tasks dispatched) — it must not block on
    # processing, so counts here are still pending/processing, never
    # completed, exactly as in production where workers are a separate
    # process. (conftest makes Celery run eagerly, but only once the
    # dispatching transaction actually commits, which happens strictly
    # after this response body was already serialized.)
    assert body["completed_documents"] == 0

    batch = Batch.objects.get(id=body["id"])
    assert batch.documents.count() == 2
    # By now (after _upload() returned, i.e. after the on_commit-dispatched
    # eager tasks have actually run) the documents are done.
    for document in batch.documents.all():
        assert document.status == Document.Status.COMPLETED
        assert document.findings.count() == 2
    batch.refresh_from_db()
    assert batch.status == Batch.Status.COMPLETED


def test_upload_schedules_one_task_per_document_without_processing_inline(
    api_client, sample_zip_bytes, monkeypatch, _upload
):
    """Uploading must not synchronously process documents — it only
    schedules one Celery task per document. We prove this by replacing
    `.delay()` with a stub (so the real task body never runs) and
    asserting the documents are left PENDING, with exactly one dispatch
    call per document."""
    calls = []
    monkeypatch.setattr(
        "batches.tasks.process_document_task.delay",
        lambda document_id: calls.append(document_id),
    )

    response = _upload(api_client, sample_zip_bytes, ["effective_date"])

    assert response.status_code == 201
    assert response.data["pending_documents"] == 2
    assert response.data["completed_documents"] == 0
    assert len(calls) == 2


def test_invalid_variables_returns_400(api_client, sample_zip_bytes, _upload):
    response = _upload(api_client, sample_zip_bytes, ["not a valid name!"])
    assert response.status_code == 400
    assert response.data["error"] == "InvalidVariablesError"


def test_empty_variables_list_returns_400(api_client, sample_zip_bytes, _upload):
    response = _upload(api_client, sample_zip_bytes, [])
    assert response.status_code == 400


def test_invalid_zip_returns_400(api_client):
    upload = SimpleUploadedFile("batch.zip", b"not a zip", content_type="application/zip")
    response = api_client.post(
        "/api/batches/",
        data={"zip_file": upload, "variables": json.dumps(["effective_date"])},
        format="multipart",
    )
    assert response.status_code == 400
    assert response.data["error"] == "ZipValidationError"


def test_non_zip_extension_rejected_by_serializer(api_client, sample_zip_bytes):
    upload = SimpleUploadedFile("batch.rar", sample_zip_bytes, content_type="application/zip")
    response = api_client.post(
        "/api/batches/",
        data={"zip_file": upload, "variables": json.dumps(["effective_date"])},
        format="multipart",
    )
    assert response.status_code == 400


def test_more_than_max_documents_rejected(api_client, settings, _upload):
    from conftest import make_zip_bytes

    settings.MAX_DOCUMENTS_PER_BATCH = 2
    data = make_zip_bytes({f"doc_{i}.txt": "x" for i in range(5)})
    response = _upload(api_client, data, ["effective_date"])
    assert response.status_code == 400
    assert response.data["error"] == "ZipValidationError"
    assert Batch.objects.count() == 0


def test_document_exceeding_size_limit_rejected(api_client, settings, _upload):
    from conftest import make_zip_bytes

    settings.MAX_DOCUMENT_SIZE_BYTES = 10
    data = make_zip_bytes({"big.txt": "x" * 1000})
    response = _upload(api_client, data, ["effective_date"])
    assert response.status_code == 400
    assert Batch.objects.count() == 0


def test_batch_list_and_detail_and_documents_endpoints(api_client, sample_zip_bytes, _upload):
    create_response = _upload(api_client, sample_zip_bytes, ["effective_date"])
    batch_id = create_response.data["id"]

    list_response = api_client.get("/api/batches/")
    assert list_response.status_code == 200
    assert list_response.data["count"] == 1

    detail_response = api_client.get(f"/api/batches/{batch_id}/")
    assert detail_response.status_code == 200
    assert detail_response.data["id"] == batch_id

    docs_response = api_client.get(f"/api/batches/{batch_id}/documents/")
    assert docs_response.status_code == 200
    assert docs_response.data["count"] == 2

    document_id = docs_response.data["results"][0]["id"]
    doc_detail_response = api_client.get(f"/api/documents/{document_id}/")
    assert doc_detail_response.status_code == 200
    assert "findings" in doc_detail_response.data
    assert len(doc_detail_response.data["findings"]) == 1


def test_batch_summary_endpoint(api_client, sample_zip_bytes, _upload):
    create_response = _upload(api_client, sample_zip_bytes, ["effective_date", "monthly_rent"])
    batch_id = create_response.data["id"]

    summary_response = api_client.get(f"/api/batches/{batch_id}/summary/")
    assert summary_response.status_code == 200
    body = summary_response.data
    assert body["total_documents"] == 2
    assert body["completed_documents"] == 2
    assert body["total_findings"] == 4
    assert body["pending_review_findings"] == 4
    assert body["accepted_findings"] == 0


def test_finding_accept_and_reject(api_client, sample_zip_bytes, _upload):
    create_response = _upload(api_client, sample_zip_bytes, ["effective_date"])
    batch_id = create_response.data["id"]
    document_id = api_client.get(f"/api/batches/{batch_id}/documents/").data["results"][0]["id"]
    finding_id = api_client.get(f"/api/documents/{document_id}/").data["findings"][0]["id"]

    accept_response = api_client.post(f"/api/findings/{finding_id}/review/", data={"action": "accept"})
    assert accept_response.status_code == 200
    assert accept_response.data["review_status"] == "accepted"

    finding = Finding.objects.get(id=finding_id)
    assert finding.review_status == Finding.ReviewStatus.ACCEPTED

    # Already decided the other way -> conflict.
    reject_response = api_client.post(f"/api/findings/{finding_id}/review/", data={"action": "reject"})
    assert reject_response.status_code == 409
    assert reject_response.data["error"] == "ConcurrentReviewConflict"

    # Re-applying the same decision is an idempotent success, not an error.
    repeat_accept_response = api_client.post(f"/api/findings/{finding_id}/review/", data={"action": "accept"})
    assert repeat_accept_response.status_code == 200
