# Future Architecture (Part 3)

Everything below is **proposed, not implemented**. Each section says
exactly what in the current codebase it builds on, and what's new.

## Real OCR / LLM extraction providers

**Implemented today:** `ExtractionService` ABC (`batches/extraction/base.py`)
+ `MockExtractionService`. Swapping providers is a one-line change in
`get_extraction_service()`.

**Proposed:** a `LLMExtractionService` (or `TextractExtractionService`,
etc.) implementing the same interface, converting provider-specific
errors into `TransientExtractionError`/`PermanentExtractionError` at the
boundary. Needs: provider credentials in settings (never in the repo),
per-provider rate-limit/circuit-breaker wrapping (see
`production_issue_case_study.md` §3), and likely a cost-tracking field on
`Finding` or `Document` (extraction isn't free anymore once it's a real
API call per variable/document).

## Editing findings

**Implemented today:** `Finding.extracted_value` is write-once (set at
extraction, never updated after). `review_status` is the only post-
extraction mutation, and it's one-way (accept/reject, not back to
pending).

**Proposed:** an `EditFindingView` that writes a new `FindingRevision` row
rather than mutating `Finding.extracted_value` in place — preserves the
original extracted value and the edit, which is also most of what "audit
history" (next section) needs for this specific case. `Finding` gains a
`current_revision` FK or just always reads its latest revision. Review
state would need to decide whether editing an already-accepted finding
resets it to pending (probably yes — an edit invalidates a prior review
decision).

## Complete audit history

**Implemented today:** `created_at`/`updated_at` on every model;
`reviewed_by`/`reviewed_at` on `Finding`. No history of intermediate
states.

**Proposed:** an `AuditLog` model (`actor`, `action`, `target_type`,
`target_id`, `before`/`after` JSON snapshot, `created_at`), written by a
small helper called from the service layer at every state-changing
operation — not by a generic model-level signal, so that what counts as
an auditable action stays a deliberate decision in the service layer
rather than "every field change on every model." For scale, this likely
becomes its own table partitioned by month, or lives in a separate
append-only store (even a log stream like Kafka/Kinesis, consumed into
cold storage) once volume makes a relational audit table itself a
performance concern — not needed at this app's current scale.

## Multiple reviewers and roles

**Implemented today:** `reviewed_by` is a free-text string; no `User`
model relationship, no roles, no permissions.

**Proposed:** real auth (Django's built-in `User` + DRF
`IsAuthenticated`/custom permission classes), a `Role` enum (`uploader`,
`reviewer`, `admin`), and `reviewed_by`/`created_by` becoming real FKs.
Review conflict handling (`review_service.review_finding`) barely
changes — it already doesn't trust reviewer identity for anything beyond
the audit trail, so adding real identity mostly strengthens that trail
rather than requiring new logic. Role-based filtering (e.g. "only show me
batches I created" or "only let reviewers see findings, not raw
documents") becomes a queryset-level permission check in the views layer.

## Persistent object storage (S3)

**Implemented today:** `DocumentStorageBackend` ABC
(`batches/storage/base.py`) + `LocalDocumentStorage`.

**Proposed:** `S3DocumentStorage` implementing the same three methods
(`save`/`open`/`delete`/`exists`) using `boto3`, registered in
`get_storage_backend()`'s backend map alongside `"local"`. `storage_key`
is already an opaque string (not a local path), so it maps directly to
an S3 object key with no model changes. Multipart upload for large files,
server-side encryption, and a lifecycle policy (e.g. move to
infrequent-access storage after N days, matching retention policy once
one exists) are the main additions beyond the interface itself. This is
also what makes horizontal scaling of `web`/`worker` replicas fully
stateless (today, local storage requires a shared volume across
replicas — see `known_limitations.md` #6).

## Higher processing volumes & distributed workers

**Implemented today:** Celery workers are already stateless and
horizontally scalable; `acks_late` + idempotent task bodies already
support running many workers safely (see `design.md` §6–7).

**Proposed, in order of how much volume justifies them:**
1. **Connection pooling (PgBouncer)** — needed as soon as worker replica
   count × `CONN_MAX_AGE` starts approaching Postgres `max_connections`
   (see `production_issue_case_study.md` §5).
2. **Dedicated queues / priority routing** (`task_routes`) so one large
   batch can't starve others sharing a worker pool (§1 of the case
   study).
3. **A real transactional outbox** for dispatch (see `design.md` §7) —
   only worth the added operational complexity once the narrow
   dispatch-failure window actually matters at your volume/SLA (e.g.
   "every document must start processing within 1 second of upload,
   with zero exceptions" is a different bar than "within 5 minutes via
   the recovery sweep," which is what's implemented).
4. **Partitioning `Document`/`Finding` by batch creation month** once
   table size makes index maintenance or `VACUUM` a concern — not before.
5. **Read replicas** for the (read-heavy) batch-list/summary endpoints,
   once write load on the primary is confirmed to be the actual
   constraint (not before — see the case study's caution about
   replication lag).

## Additional document formats and extraction rules

**Implemented today:** `ALLOWED_DOCUMENT_EXTENSIONS` is a flat allow-list
checked by extension only; the mocked extraction service doesn't actually
parse document content.

**Proposed:** once a real extraction provider is in place (first
section), format support is largely delegated to it — most OCR/LLM
providers accept a wide format range directly. What stays app-side:
per-format validation beyond extension (e.g. actually opening a PDF to
confirm it's not corrupt before dispatching, not just trusting the
`.pdf` suffix — a cheap additional check at upload time using a format
sniffing library). "Extraction rules" (e.g. regex/template hints per
variable, or per-document-type variable sets) would be a new
`ExtractionTemplate` model the user selects or that's inferred from
document type, feeding structured hints into the (real) extraction call
instead of just a flat variable-name list — a genuine new feature, not a
small extension of the current `variables: list[str]` contract.
