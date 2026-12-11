# Assumptions and Trade-offs

## Assumptions

1. **No authentication/authorization in scope.** The assignment doesn't
   mention users, auth, or RBAC, and explicitly lists "multiple reviewers
   and user roles" as future scope. `created_by` / `reviewed_by` are
   free-text (read from an `X-User` header / request body) rather than
   FKs to a `User` model, so a real auth layer can be slotted in later
   without a data migration that has to guess at identity.
2. **One extraction call per document covers all its missing variables.**
   The mocked provider's `extract()` takes a list of variables and
   returns a value per variable in one call, rather than one call per
   variable. This is both more realistic for a real OCR/LLM provider
   (which would want one pass over the document, not N) and cheaper.
3. **Allowed document formats are `.pdf`, `.docx`, `.txt`** (configurable
   via `ALLOWED_DOCUMENT_EXTENSIONS`). The assignment doesn't specify a
   format list; these three cover "contract documents" plausibly and
   `.txt` makes the test suite and sample data trivial to generate
   without a PDF-generation dependency.
4. **A "document" inside the ZIP is any non-directory entry at any
   depth**, not just top-level files. `PurePosixPath(name).name` is used
   as the display filename, so `folder/contract.pdf` is accepted and
   shown as `contract.pdf` (its `sequence` still disambiguates it from
   same-named files elsewhere in the archive).
5. **Variable names are identifiers, not free text**: `^[A-Za-z][A-Za-z0-9_]{0,99}$`,
   max 50 variables per batch. The assignment's examples
   (`effective_date`, `monthly_rent`, ...) are all valid identifiers;
   this guards against pathological input (e.g. a 10MB "variable name")
   without being asked to design a full extraction-template DSL.
6. **A batch's `variables` list is immutable after creation.** There's no
   endpoint to add a variable to an existing batch; you'd create a new
   batch. Findings are keyed by `(document, variable_name)`, so this
   avoids defining what "add a variable to 600 already-completed
   documents" means mid-flight.
7. **Findings are never edited**, per the assignment's explicit future
   scope. Review is accept/reject only; there's no endpoint to change
   `extracted_value`.
8. **Review identity is advisory, not enforced.** `reviewed_by` is
   whatever string the caller sends; nothing stops the same person from
   "becoming" two different reviewers across two requests. Acceptable
   without auth in scope (see #1); the conflict-detection logic itself
   doesn't depend on reviewer identity being trustworthy — it depends only
   on `review_status` already being non-`PENDING`.
9. **Local filesystem storage is sufficient for this submission.** The
   assignment explicitly separates "configurable local storage... with a
   clean abstraction that can later support S3" from actually needing S3;
   we built the abstraction (`DocumentStorageBackend`) and the local
   implementation, and documented the S3 swap rather than implementing it
   (nothing in the assignment's test list requires S3, and credentials for
   a real bucket aren't something to invent for a take-home).

## Trade-offs (each chosen deliberately, alternative noted)

| Decision | Alternative considered | Why rejected here |
|---|---|---|
| Batch/document counts computed via `GROUP BY` on read | Denormalized counter columns, incremented per completion | Reintroduces the exact lost-update race the assignment warns about; aggregation is cheap at the 1,000-doc cap (see design.md §4) |
| `transaction.on_commit` + a periodic recovery sweep for dispatch reliability | A full transactional outbox table + relay process | Outbox closes the dispatch-failure window completely, but adds a second moving part and a second place to get stuck; the window it closes is already narrow and the sweep's 5-minute `STUCK_PENDING_THRESHOLD_MINUTES` catches it practically. Revisit if volume/SLA ever demand zero-gap guarantees (see future_architecture.md) |
| One Celery task per document | Chunked tasks (N documents per task) | A single slow/failing document in a chunk would block or fail the whole chunk's progress reporting and retry semantics; per-document tasks give per-document retry, status, and parallelism, which is exactly what the batch-tracking requirements ask for. The cost (more task overhead at very high N) isn't material at the 1,000-document cap |
| Retry-exhaustion counted via `Document.attempt_count` (DB) | Celery's `self.request.retries` (in-memory) | The recovery sweep re-dispatches documents as *fresh* tasks, which resets `request.retries` to 0 — using it would let a chronically-failing document retry forever across recovery cycles |
| Storage-first, then DB transaction, when creating a batch | DB transaction first, then storage writes | Writing storage after the DB commit can leave a committed `Document` row pointing at a file that was never written (which a worker then fails to open — worse than an orphaned, unreferenced file on disk) |
| Symlinks in the ZIP are rejected outright | Resolve and validate symlink targets | Simpler and strictly safer; nothing in "contract documents" plausibly needs a symlink inside the archive |
| `review_finding` treats a repeated *identical* decision as success, a *different* one as 409 | Always 409 once decided (no idempotent re-apply) | A client retrying a timed-out request that actually succeeded shouldn't see an error for doing nothing new; a genuinely conflicting decision (different reviewer, different verdict) still needs to surface as a real conflict |
| drf-spectacular for OpenAPI | Hand-written OpenAPI YAML | Schema stays in sync with the actual serializers/views by construction; hand-written specs drift |
