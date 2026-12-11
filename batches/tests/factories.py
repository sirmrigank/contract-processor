import uuid

from batches.models import Batch, Document
from batches.storage import get_storage_backend


def create_batch_with_document(variables=None, file_content: bytes = b"hello world") -> tuple[Batch, Document]:
    variables = variables or ["effective_date", "monthly_rent"]
    batch = Batch.objects.create(
        variables=variables,
        zip_filename="test.zip",
        total_documents=1,
        status=Batch.Status.PROCESSING,
    )
    storage_key = f"uploads/{uuid.uuid4()}.txt"
    get_storage_backend().save(storage_key, file_content)
    document = Document.objects.create(
        batch=batch,
        sequence=0,
        original_filename="contract.txt",
        storage_key=storage_key,
        size_bytes=len(file_content),
        status=Document.Status.PENDING,
    )
    return batch, document
