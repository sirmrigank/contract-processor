# Architecture Diagram

```mermaid
flowchart TB
    subgraph Client
        C[API client / curl / Swagger UI]
    end

    subgraph WebTier["Web tier (Gunicorn, stateless, scalable)"]
        API["DRF API\nbatches/views.py"]
        SVC["Service layer\nbatches/services/*"]
        API --> SVC
    end

    subgraph Storage
        FS[("Document storage\nLocalDocumentStorage\n(S3-ready interface)")]
    end

    DB[("PostgreSQL\nBatch / Document / Finding")]
    REDIS[("Redis\nCelery broker + result backend")]

    subgraph WorkerTier["Celery workers (stateless, horizontally scalable)"]
        W1["worker: process_document_task"]
        W2["worker: process_document_task"]
        BEAT["beat: recover_stuck_documents\n(every minute)"]
    end

    EXT[["Extraction service\nMockExtractionService today\n(real OCR/LLM later, same interface)"]]

    C -->|"POST /api/batches/\n(ZIP + variables)"| API
    C -->|"GET /api/batches/{id}/\nGET .../documents/ .../summary/"| API
    C -->|"GET /api/documents/{id}/"| API
    C -->|"POST /api/findings/{id}/review/\n(accept/reject)"| API

    SVC -->|"validate + create rows\n(one DB transaction)"| DB
    SVC -->|"stream & persist document bytes"| FS
    SVC -->|"transaction.on_commit:\none task per document"| REDIS

    REDIS --> W1
    REDIS --> W2
    W1 -->|"claim (select_for_update)\nwrite findings\nfinalize batch"| DB
    W2 -->|"claim (select_for_update)\nwrite findings\nfinalize batch"| DB
    W1 -->|"read document bytes"| FS
    W2 -->|"read document bytes"| FS
    W1 --> EXT
    W2 --> EXT

    BEAT -->|"sweep stuck PENDING/PROCESSING\n(every minute)"| DB
    BEAT -->|"re-enqueue"| REDIS

    API -->|"read-only aggregate queries\n(GROUP BY status, no stored counters)"| DB
```

## Reviewer workflow (sequence)

```mermaid
sequenceDiagram
    participant U as Uploader
    participant API as DRF API
    participant DB as Postgres
    participant Q as Redis/Celery
    participant W as Worker
    participant R as Reviewer

    U->>API: POST /batches/ (ZIP + variables)
    API->>DB: validate + create Batch/Documents (1 txn)
    API-->>U: 201 {status: processing, pending_documents: N}
    DB-->>Q: on_commit: one task per document

    loop per document
        Q->>W: process_document_task(document_id)
        W->>DB: claim (select_for_update)
        W->>W: call extraction service
        W->>DB: upsert Findings, mark document COMPLETED/FAILED
        W->>DB: finalize_batch_status_if_done (select_for_update on Batch)
    end

    R->>API: GET /documents/{id}/
    API-->>R: document + findings (review_status=pending)
    R->>API: POST /findings/{id}/review/ {action: accept}
    API->>DB: select_for_update on Finding, apply if still PENDING
    API-->>R: 200 (or 409 if already decided differently)
```

## State machines

```mermaid
stateDiagram-v2
    [*] --> PENDING: Batch created (same txn as Documents)
    PENDING --> PROCESSING: flipped before commit
    PROCESSING --> COMPLETED: all documents terminal, 0 failed
    PROCESSING --> COMPLETED_WITH_ERRORS: all documents terminal, >=1 failed
    COMPLETED --> [*]
    COMPLETED_WITH_ERRORS --> [*]
```

```mermaid
stateDiagram-v2
    [*] --> PENDING: Document row created
    PENDING --> PROCESSING: claimed (select_for_update)
    PROCESSING --> PENDING: recovery sweep (stuck, not yet over attempt cap)
    PROCESSING --> COMPLETED: all variables extracted
    PROCESSING --> FAILED: permanent error, or retries/attempts exhausted
    COMPLETED --> [*]
    FAILED --> [*]
```
