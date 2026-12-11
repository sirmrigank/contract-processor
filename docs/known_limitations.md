# Known Limitations

1. **Dispatch-failure window isn't fully closed, only bounded.** As
   discussed in `design.md` §7, a crash between the DB commit and the
   `on_commit` callback's `task.delay()` succeeding can leave a document
   `PENDING` with nothing enqueued. The recovery sweep catches this within
   `STUCK_PENDING_THRESHOLD_MINUTES` (default 5), not instantly. A full
   transactional outbox would close the gap completely at the cost of a
   second moving part — deferred (see `future_architecture.md`).

2. **Orphaned files on partial upload failure.** Document bytes are
   written to storage *before* the DB transaction that creates the
   `Batch`/`Document` rows. If that transaction then fails (e.g. a DB
   outage mid-upload), the already-written files are never referenced by
   any row and are never cleaned up. They're harmless (UUID-keyed, not
   served anywhere), but there's no garbage-collection job for them in
   this submission.

3. **No batch/document deletion or cancellation API.** You can't cancel
   an in-flight batch, nor delete a completed one through the API (only
   via Django admin, which cascades). Cancelling a batch with Celery tasks
   already in the broker's queue would need either task revocation (not
   reliable against already-started tasks) or the task body re-checking a
   "cancelled" flag on every claim — neither is implemented.

4. **No rate limiting / per-user quotas.** Nothing stops one client from
   uploading many 1,000-document batches back-to-back and saturating the
   worker pool. `DEFAULT_THROTTLE_CLASSES` is wired up but empty.

5. **Mocked extraction has no real failure taxonomy.** `MockExtractionService`
   injects transient/permanent failures at configurable flat rates; it
   doesn't model realistic failure correlation (e.g. a bad batch of
   scanned PDFs all failing together) the way a real OCR/LLM provider
   outage would. Fine for exercising retry/backoff logic, not a substitute
   for load-testing against a real provider.

6. **Local storage doesn't scale past one machine.** `LocalDocumentStorage`
   writes to a filesystem path; running multiple `web`/`worker` replicas
   against the same `MEDIA_ROOT` requires a shared volume (as
   `docker-compose.yml` does via the `media_data` named volume) — this
   works for the compose setup here but is explicitly the reason the
   storage abstraction exists (swap for S3 once there's more than one
   machine's local disk involved; see `future_architecture.md`).

7. **No audit trail beyond `updated_at` / `reviewed_by` / `reviewed_at`.**
   There's no history of *who* created a batch when multiple requests hit
   it, no record of a finding's extraction being retried N times beyond
   the current `attempt_count`, and no immutable audit log. The assignment
   lists "complete audit history" as future scope; nothing here precludes
   adding an `AuditLog` model later, but it isn't built.

8. **Celery Beat's schedule store is the default (file-based `shelve`)**,
   not `django-celery-beat`'s DB-backed scheduler. Fine for one periodic
   task that never needs runtime reconfiguration; would need revisiting
   if recovery thresholds needed to be tunable without a redeploy.

9. **Pagination is page-number based, not cursor-based.** Fine at the
   scale here; deep pagination over a very large number of batches would
   eventually want `CursorPagination`.

10. **OpenAPI examples are schema-derived, not hand-curated.** drf-spectacular
    produces accurate request/response shapes but generic example values;
    the curl examples in the README fill that gap for human readers.

11. **Thread-based concurrency tests occasionally log a benign Postgres
    teardown warning** (`database "test_contractproc" is being accessed by
    other users`) when a test thread's connection hasn't been reaped by
    the OS by the time pytest-django drops the test database. It does not
    affect test correctness (all assertions already ran); it's a timing
    artifact of opening real OS threads/connections in a test process.
