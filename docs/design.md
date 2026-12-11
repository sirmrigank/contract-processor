# Design Document

## 1. Architecture

A **modular monolith**: one Django project (`config`), one app (`batches`)
with internal module boundaries, plus independently-scalable Celery
workers. No microservices, no Kafka, no Kubernetes — the assignment
explicitly asks that these be avoided, and nothing about this problem's
scale (≤1,000 documents/batch) needs them.

```
Client → DRF API (views) → service layer (batches/services) → models
                                   │
                                   ├─ storage/        (document bytes)
                                   └─ on commit → Celery (tasks.py)
                                                      │
                                                      ├─ extraction/ (mocked provider)
                                                      └─ services (same layer, re-used)
```

Dependency direction follows the Clean Architecture rule in this repo's
AGENTS.md: `views → services → models`. Views never touch models directly
for anything beyond trivial querysets wired through a service function;
business rules (zip validation, idempotent processing, review conflict
handling, batch finalization) live in `batches/services/*.py` and are unit
tested without Django's request/response cycle or Celery.

**Two seams, deliberately kept thin, for the two "replace this later"
points the assignment calls out:**

- `batches/storage/` — `DocumentStorageBackend` ABC, with `LocalDocumentStorage`
  as the only implementation. Swapping to S3 means adding one class and a
  line in `get_storage_backend()`'s registry; nothing else changes.
- `batches/extraction/` — `ExtractionService` ABC, with `MockExtractionService`
  as the only implementation. A real OCR/LLM provider implements the same
  three-line interface (`extract(file_bytes, filename, variables) ->
  list[ExtractedVariable]`, raising `TransientExtractionError` or
  `PermanentExtractionError`).

## 2. Data model

```
Batch 1───* Document 1───* Finding
```

### `Batch`
| Field | Notes |
|---|---|
| `id` (UUID, pk) | Opaque external identifier (never a sequential int — avoids batch-count leakage, matches the API's `batch_id` UUID path params) |
| `status` | `pending → processing → {completed, completed_with_errors}` |
| `variables` (JSON) | Ordered list of variable names, snapshotted at upload time — later changes to "what to extract" don't retroactively affect an in-flight batch |
| `total_documents` | Snapshot at creation; immutable. Used as the denominator for progress %, independent of document-count aggregates |
| `zip_filename`, `created_by`, `error_message`, timestamps | |

**No stored `pending_documents`/`completed_documents` counter columns.**
See §4 below — this is a deliberate choice, not an oversight.

### `Document`
| Field | Notes |
|---|---|
| `id` (UUID, pk) | |
| `batch` (FK, CASCADE) | |
| `sequence` | Position within the ZIP; `unique_together(batch, sequence)` |
| `original_filename` | As it appeared in the ZIP — **not** unique; duplicates inside one ZIP are allowed (see §5) |
| `storage_key` | Opaque, UUID-derived, globally unique; never derived from user input |
| `status` | `pending → processing → {completed, failed}` |
| `attempt_count` | Incremented on every processing attempt (claim); the durable retry counter (see §6) |
| `processing_started_at` | Set when claimed; used by the recovery sweep to detect staleness |
| `error_message`, `size_bytes`, timestamps | |

Indexes: `(batch, status)` (status breakdowns), `(status, processing_started_at)`
and `(status, created_at)` (recovery sweep's two queries).

### `Finding`
| Field | Notes |
|---|---|
| `id` (UUID, pk) | |
| `document` (FK, CASCADE) | |
| `variable_name`, `extracted_value` | |
| `extraction_status` | `pending → {success, failed}` |
| `review_status` | `pending → {accepted, rejected}` — **one-way**; editing is explicitly future scope (assignment) |
| `reviewed_by`, `reviewed_at` | |
| **`UniqueConstraint(document, variable_name)`** | The load-bearing constraint for idempotency — see §6 |

**Deletion behaviour:** all three use `on_delete=CASCADE` from child to
parent (deleting a Batch deletes its Documents and Findings). There is no
soft-delete in scope; nothing in the assignment asks for batch deletion,
and adding it would mean deciding what happens to in-flight Celery tasks
referencing a deleted batch — explicitly deferred (see known_limitations.md).

## 3. State machines

**Batch:** `PENDING → PROCESSING → {COMPLETED, COMPLETED_WITH_ERRORS}`
(terminal). `PENDING` is transient — a batch is flipped to `PROCESSING`
in the same DB transaction that creates its documents, before any task
runs. The only other transition (`PROCESSING → terminal`) is decided by
`finalize_batch_status_if_done` (§4) and never reversed.

**Document:** `PENDING → PROCESSING → {COMPLETED, FAILED}` (terminal).
`PROCESSING → PENDING` is the one exception — the recovery sweep resets a
stuck document back to `PENDING` to be re-claimed, which is safe precisely
because re-entering `PENDING` re-enters the same state machine from the
top, not a new one.

**Finding:** `extraction_status`: `PENDING → {SUCCESS, FAILED}`.
`review_status`: `PENDING → {ACCEPTED, REJECTED}` (terminal, one human
decision; re-applying the *same* decision is treated as an idempotent
no-op, not an error — see `review_service.review_finding`).

## 4. Why batch counters are computed, not stored

An earlier draft kept `Batch.pending_documents` / `completed_documents` as
integer columns, incremented by each worker as documents finish. That
design has a correctness bug built in: two workers finishing two
documents of the same batch within milliseconds of each other both do a
read-increment-write on the *same* counter row. Under `READ COMMITTED`
(Postgres's default) that's a lost update unless every increment also
takes a row lock — at which point every document completion in a batch
serializes on one row anyway, which is the exact "increased DB load /
contention" failure mode the assignment's Part 2 asks you to diagnose.

Since a batch is capped at 1,000 documents, `GROUP BY status` over one
batch's documents is cheap (`(batch, status)` index makes it an index-only
scan) and is **always correct by construction** — there is no counter to
go stale or get lost. `batch_service.get_document_status_counts` /
`get_finding_status_counts` do this for a single batch; the list endpoint
uses conditional aggregation (`annotate_document_counts`) to compute the
same breakdown for every row of a page in one query, avoiding N+1.

The one thing that *is* a genuinely racy, mutable piece of state is
`Batch.status` itself — and that race is handled explicitly:

```python
with transaction.atomic():
    batch = Batch.objects.select_for_update().get(id=batch_id)
    if batch.status in TERMINAL: return                 # already decided
    counts = get_document_status_counts(batch)
    if counts[PENDING] + counts[PROCESSING] > 0: return  # not done yet
    batch.status = COMPLETED_WITH_ERRORS if counts[FAILED] else COMPLETED
    batch.save(...)
```

`select_for_update()` means whichever of the (possibly several) workers
finishing a batch's last documents gets there first wins the lock, makes
the decision, and commits; every other concurrent caller then either
observes the now-terminal status and no-ops, or re-derives the identical
decision. The status can only move forward, never flap — proven in
`tests_integration/test_concurrency.py::test_concurrent_batch_finalization_converges_to_correct_status`
and `::test_select_for_update_actually_serializes_batch_finalization`.

## 5. ZIP validation and duplicate filenames

`zip_validation.validate_zip_archive` makes **two passes**, deliberately:

1. **Metadata-only pass** (`ZipFile.infolist()`): checks file count, path
   safety, extension, per-file size, and compression ratio *without
   decompressing anything*. A 1000-entry zip bomb is rejected in
   milliseconds, never materializing its claimed uncompressed size.
2. **Streaming pass** (`iter_entry_contents`), only reached if (1) passed
   for the *entire* archive: decompresses and persists one entry at a
   time, bounding peak memory to roughly one document's size rather than
   the whole batch's.

Path traversal: every member name is rejected if it's absolute, contains
`..` components, contains a backslash (Windows-style traversal smuggled
into a POSIX zip), or is a symlink (checked via the Unix mode bits in
`external_attr`).

Zip bombs: guarded two ways — a per-entry compression-ratio ceiling
(`ZIP_MAX_COMPRESSION_RATIO`, catches one wildly-compressed entry even if
its absolute size is small) and a running total of declared uncompressed
size across the archive (`ZIP_MAX_UNCOMPRESSED_BYTES`).

Duplicate filenames: explicitly **allowed**. `original_filename` is
display-only; the actual identity/ordering key is `sequence` (position in
the archive, `unique_together(batch, sequence)`), and the on-disk key is a
UUID (`storage_key`), never derived from the filename. Two files both
named `contract.pdf` inside one ZIP get two distinct `Document` rows and
two distinct files on disk — no collision, no silent overwrite.

## 6. Idempotency and at-least-once execution

This is the crux of the assignment's reliability requirements, so it's
worth stating the model precisely:

**We do not attempt exactly-once task execution.** Celery (with
`acks_late=True`, `reject_on_worker_lost=True`) gives **at-least-once**
delivery: if a worker dies after starting a task but before acking it,
the broker redelivers it to another worker. The same document can
therefore genuinely be processed by two overlapping task executions. We
make that safe rather than trying (and failing) to prevent it:

1. **Claim, don't assume.** `document_service.claim_document_for_processing`
   does a `select_for_update()` read-check-write inside one transaction:
   only a document still `PENDING` is claimed (flipped to `PROCESSING`,
   `attempt_count += 1`). A second concurrent delivery blocks on the row
   lock, then sees `PROCESSING` (not `PENDING`) and raises
   `DocumentBeingProcessedElsewhere` — a clean no-op, not an error.
   Proven under real Postgres row-locking in
   `test_concurrent_duplicate_task_delivery_processes_document_exactly_once`.
2. **Idempotent writes, belt-and-suspenders.** Findings are written via
   `update_or_create(document, variable_name)` — safe even if, somehow, a
   second write for the same variable lands. The actual guarantee is the
   DB-level `UniqueConstraint(document, variable_name)`: even a direct
   `.create()` racing another insert gets an `IntegrityError`, not a
   silent duplicate row. Application logic is the fast path; the
   constraint is what's actually relied upon.
3. **Resumable, not restart-from-scratch.** If a document crashes after
   extracting 3 of 5 variables, the next attempt
   (`claim_document_for_processing`) computes `missing_variables` as "the
   batch's variables minus ones that already have a `SUCCESS` finding"
   and only re-asks the extraction provider for those — cheaper, and
   avoids re-deriving (and thus risking non-determinism in) values
   that already succeeded.
4. **Durable retry counting.** The transient-error retry/give-up decision
   in `tasks.process_document_task` is driven by `Document.attempt_count`
   (persisted), not Celery's in-memory `self.request.retries`. The latter
   resets to 0 every time a document is dispatched as a *fresh* task —
   which is exactly what the recovery sweep does — so using it would let
   a chronically-failing document retry forever across recovery cycles.
   `attempt_count` survives that.

## 7. Reliable dispatch and the recovery sweep

Three things must each be true for a document to actually get processed,
and each can independently fail:

1. The `Document` row must be **committed**.
2. A Celery task must be **enqueued** for it.
3. A worker must **pick it up and finish** it.

(1) and (2) are ordered with `transaction.on_commit()`: the task is never
enqueued for a document the DB transaction might still roll back, and the
enqueue happens as soon as possible after the commit that makes the
document visible. This closes the "task fires for a row that doesn't
exist yet" failure mode, but it does **not** close every window — if the
process crashes, or the broker is briefly unreachable, in the gap between
the commit and the `on_commit` callback actually completing
`task.delay(...)`, the document is committed as `PENDING` with nothing
ever enqueued for it. Building a fully transactional outbox (a
`PendingTaskDispatch` table written in the *same* transaction as the
Document rows, drained by a separate relay process) would close that gap
completely — we rejected it here as disproportionate: it adds a second
moving part (the relay) and a second place dispatch can get stuck, to
protect against a failure window that's already narrow (milliseconds) and
that we have a working safety net for anyway (next paragraph). This
trade-off is revisited in `docs/future_architecture.md` for when volume
actually justifies it.

(3) can fail from a worker crashing mid-task in a way `acks_late` /
`reject_on_worker_lost` doesn't catch (e.g. a lost broker connection,
not a lost worker process), leaving a document stuck at `PROCESSING`
forever.

**The recovery sweep (`recovery_service.recover_stuck_documents`, run
every minute by Celery Beat, and triggerable on demand via
`manage.py recover_stuck_documents`) is the single mechanism that catches
both failure windows:**

- `status=PENDING` older than `STUCK_PENDING_THRESHOLD_MINUTES` → the
  dispatch-failure window; just re-enqueue it (it's still correctly
  `PENDING`, no state to fix).
- `status=PROCESSING` older than `STUCK_PROCESSING_THRESHOLD_MINUTES`
  (well above the Celery task time limit, so it never fires on a document
  that's merely slow) → reset to `PENDING` (clearing the stale
  `processing_started_at`) and re-enqueue, *unless* `attempt_count`
  has already exceeded the configured cap, in which case it's marked
  `FAILED` permanently instead of looping forever.

Because the task body is idempotent (§6), re-enqueuing a document that
either window applies to is always safe — at worst it re-derives findings
that already existed.

## 8. Concurrent review

`review_service.review_finding` takes the same `select_for_update()`
approach as batch finalization: the row lock serializes two reviewers
racing the same `Finding`. The second reviewer sees either (a) the exact
decision they were about to make — treated as an idempotent success
(handles client retries of a timed-out request), or (b) a *different*
decision already recorded — returned as `409 Conflict`
(`ConcurrentReviewConflict`), never silently overwritten. Proven under
real concurrency in `test_concurrent_reviewers_only_one_decision_wins`.

## 9. Security notes

- Upload is validated end-to-end before any row or task is created — an
  attacker gets one shot per request, not a partially-processed batch to
  pick through.
- `storage_key` and `Document.id`/`Batch.id` are UUIDs never derived from
  user input; there is no path from a crafted filename to an arbitrary
  filesystem path (`LocalDocumentStorage._resolve` additionally asserts
  the resolved path stays under `MEDIA_ROOT`, as defence in depth beyond
  the ZIP-level traversal check).
- Allowed extensions are an explicit allow-list (`ALLOWED_DOCUMENT_EXTENSIONS`),
  not a deny-list.
