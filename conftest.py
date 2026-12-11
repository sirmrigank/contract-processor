import io
import os
import zipfile

import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")


@pytest.fixture(autouse=True)
def _fast_test_settings(settings, tmp_path):
    """Sane defaults for every test: synchronous Celery, deterministic mock
    extraction (no injected failures unless a test opts in), isolated media
    root per test so tests never touch real uploaded files or each other.
    """
    settings.CELERY_TASK_ALWAYS_EAGER = True
    settings.CELERY_TASK_EAGER_PROPAGATES = True
    settings.MEDIA_ROOT = str(tmp_path / "media")
    settings.EXTRACTION_TRANSIENT_FAILURE_RATE = 0.0
    settings.EXTRACTION_PERMANENT_FAILURE_RATE = 0.0
    settings.EXTRACTION_MIN_LATENCY_SECONDS = 0
    settings.EXTRACTION_MAX_LATENCY_SECONDS = 0


def make_zip_bytes(files: dict[str, bytes | str]) -> bytes:
    """Build an in-memory ZIP from {member_name: content}. Shared helper
    for both unit and integration tests."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            data = content.encode() if isinstance(content, str) else content
            zf.writestr(name, data)
    buf.seek(0)
    return buf.read()


@pytest.fixture
def sample_zip_bytes():
    return make_zip_bytes(
        {
            "contract_1.txt": "Effective Date: 2026-01-01\nMonthly Rent: 20000\n",
            "contract_2.txt": "Effective Date: 2026-02-01\nMonthly Rent: 25000\n",
        }
    )
