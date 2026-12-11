"""Builds a sample ZIP of fake rent-agreement documents — used by the
generate_sample_zip management command and by the download-sample-zip
API endpoint, so the two share one definition of what a "sample batch"
looks like.
"""
import io
import zipfile

SAMPLE_CONTRACT_TEXT = """\
RENT AGREEMENT

This agreement is made between the Landlord and the Tenant for the property
located at {address}.

1. Monthly Rent: INR {rent}
2. Security Deposit: INR {deposit}
3. Notice Period: {notice} days
4. Effective Date: {effective_date}
5. Governing Law: Laws of India

Signed,
Landlord & Tenant
"""

MAX_SAMPLE_DOCUMENTS = 50


def build_sample_zip_bytes(count: int = 5) -> bytes:
    """Returns the bytes of a ZIP containing `count` fake rent-agreement
    .txt files, suitable for uploading straight to POST /api/batches/.
    """
    count = max(1, min(count, MAX_SAMPLE_DOCUMENTS))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for i in range(1, count + 1):
            content = SAMPLE_CONTRACT_TEXT.format(
                address=f"{i} MG Road, Bengaluru",
                rent=15000 + i * 500,
                deposit=50000 + i * 1000,
                notice=30,
                effective_date="2026-01-01",
            )
            zf.writestr(f"rent_agreement_{i:03d}.txt", content)
    return buffer.getvalue()
