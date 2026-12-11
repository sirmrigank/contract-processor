import io
import zipfile

import pytest
from rest_framework.test import APIClient

pytestmark = pytest.mark.django_db


def test_ui_home_renders():
    client = APIClient()
    response = client.get("/")
    assert response.status_code == 200
    assert b"Contract Batches" in response.content
    assert b"<script>" in response.content


def test_documents_endpoint_honors_page_size_query_param(sample_zip_bytes, monkeypatch):
    import json

    from django.core.files.uploadedfile import SimpleUploadedFile

    client = APIClient()
    monkeypatch.setattr("batches.tasks.process_document_task.delay", lambda document_id: None)
    upload = SimpleUploadedFile("batch.zip", sample_zip_bytes, content_type="application/zip")
    create_response = client.post(
        "/api/batches/",
        data={"zip_file": upload, "variables": json.dumps(["effective_date"])},
        format="multipart",
    )
    batch_id = create_response.data["id"]

    response = client.get(f"/api/batches/{batch_id}/documents/?page_size=1")
    assert response.status_code == 200
    assert len(response.data["results"]) == 1
    assert response.data["count"] == 2  # sample_zip_bytes has 2 documents


def test_sample_zip_download_returns_a_valid_zip_with_requested_count():
    client = APIClient()
    response = client.get("/api/sample-zip/?count=3")

    assert response.status_code == 200
    assert response["Content-Type"] == "application/zip"
    assert "sample_batch.zip" in response["Content-Disposition"]

    with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
        assert zf.testzip() is None
        assert len(zf.namelist()) == 3


def test_sample_zip_download_is_uploadable_as_a_batch(monkeypatch):
    import json

    from django.core.files.uploadedfile import SimpleUploadedFile

    client = APIClient()
    monkeypatch.setattr("batches.tasks.process_document_task.delay", lambda document_id: None)

    zip_bytes = client.get("/api/sample-zip/?count=2").content
    upload = SimpleUploadedFile("sample_batch.zip", zip_bytes, content_type="application/zip")
    response = client.post(
        "/api/batches/",
        data={"zip_file": upload, "variables": json.dumps(["effective_date"])},
        format="multipart",
    )
    assert response.status_code == 201
    assert response.data["total_documents"] == 2


def test_sample_zip_download_count_is_bounded():
    client = APIClient()
    response = client.get("/api/sample-zip/?count=9999")
    with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
        assert len(zf.namelist()) <= 50  # MAX_SAMPLE_DOCUMENTS, not an unbounded response
