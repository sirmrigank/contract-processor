# Requirements Checklist

Maps every assignment requirement to its implementation and its test.
"Official PDF" refers to the original take-home assignment brief.

## Part 1 — Application

| Requirement | Implementation | Test |
|---|---|---|
| ZIP upload, up to 1,000 docs | `POST /api/batches/` → `batch_service.create_batch_from_upload` | `test_zip_validation.py::test_too_many_documents_is_rejected`, `test_batch_api.py::test_more_than_max_documents_rejected` |
| Up to 15MB per document | `zip_validation.validate_zip_archive` (`MAX_DOCUMENT_SIZE_BYTES`) | `test_zip_validation.py::test_document_exceeding_size_limit_is_rejected`, `test_batch_api.py::test_document_exceeding_size_limit_rejected` |
| Validate ZIP integrity | `zf.testzip()` + `BadZipFile` handling | `test_zip_validation.py::test_not_a_zip_file_is_rejected`, `test_batch_api.py::test_invalid_zip_returns_400` |
| Reject unsupported formats | Extension allow-list (`ALLOWED_DOCUMENT_EXTENSIONS`) | `test_zip_validation.py::test_unsupported_extension_is_rejected` |
| Path traversal protection | `_is_safe_member_name` + symlink rejection | `test_zip_validation.py::test_path_traversal_is_rejected` (parametrized, incl. Windows-style) |
| Zip-bomb / decompressed-size protection | Per-entry compression ratio + total uncompressed cap, metadata-only first pass | `test_zip_validation.py::test_zip_bomb_compression_ratio_is_rejected`, `::test_total_uncompressed_size_limit_is_rejected` |
| Empty ZIP handling | Rejected with a clear error | `test_zip_validation.py::test_empty_zip_is_rejected` |
| Duplicate filenames handled safely | `sequence` + UUID `storage_key`, not filename-keyed | `test_zip_validation.py::test_duplicate_filenames_are_allowed_and_ordered` |
| Validate entire archive before scheduling | Two-pass validation completes (or raises) before any `Document`/task is created | `test_batch_api.py::test_more_than_max_documents_rejected` (asserts `Batch.objects.count() == 0` on rejection) |
| Store batch metadata + document records | `Batch`, `Document` models | `test_batch_api.py::test_successful_zip_upload_creates_batch_and_documents` |
| Configurable local storage, S3-ready abstraction | `batches/storage/` (`DocumentStorageBackend` ABC + `LocalDocumentStorage`) | exercised by every processing test (reads/writes go through it); design documented in `design.md` §1 |
| User-provided variables, validated, associated with every document | `batch_service.validate_variables`, `Batch.variables` (JSON), every `Document`'s findings derive from it | `test_batch_api.py::test_invalid_variables_returns_400`, `::test_empty_variables_list_returns_400`, `test_zip_validation.py` n/a — see `document_service.py` tests for per-doc association |
| Upload does not synchronously process | `transaction.on_commit` dispatch, one task per document | `test_batch_api.py::test_upload_schedules_one_task_per_document_without_processing_inline` |
| One task per document (justified) | `process_document_task` per `Document` | see `design.md` §1 and assumptions_and_tradeoffs.md table |
| Multiple concurrent workers | Celery workers are stateless; `docker-compose.yml` `worker` service, scalable via `--scale` | `tests_integration/test_concurrency.py` (real threads/connections) |
| Configurable worker concurrency | `CELERY_WORKER_CONCURRENCY` env var, used in `docker-compose.yml` command | n/a (config) |
| Task timeouts | `soft_time_limit`/`time_limit` on `process_document_task` | n/a (config, exercised implicitly by not hanging in test suite) |
| Retry policy: exponential backoff + jitter, max retries, retryable vs permanent | `tasks.py` — `TransientExtractionError` retried with `2**attempt` backoff (capped) via `self.retry`; `PermanentExtractionError` never retried; `Document.attempt_count` caps total attempts | `test_document_processing.py::test_transient_extraction_failure_retries_with_backoff`, `::test_transient_failures_exhausting_retries_marks_document_permanently_failed`, `::test_permanent_extraction_failure_marks_document_failed_without_retry` |
| Prevent duplicate processing creating duplicate findings | `claim_document_for_processing` (select_for_update) + `Finding` unique constraint + `update_or_create` | `test_document_processing.py::test_duplicate_task_execution_does_not_duplicate_findings`, `::test_finding_unique_constraint_prevents_duplicate_rows_even_on_direct_insert`, `tests_integration::test_concurrent_duplicate_task_delivery_processes_document_exactly_once` |
| Failed tasks can eventually be recovered | `recovery_service.recover_stuck_documents` (Celery Beat, every minute) + management command | `test_recovery.py` (4 tests) |
| Processing status observable | `GET /batches/{id}/`, `.../documents/`, `/summary/`, `/documents/{id}/` | `test_batch_api.py::test_batch_list_and_detail_and_documents_endpoints`, `::test_batch_summary_endpoint` |
| Mocked extraction service, randomly generated values | `MockExtractionService` | `test_document_processing.py::test_successful_extraction_creates_findings_and_completes_document` |
| Extraction isolated behind swappable interface | `ExtractionService` ABC | `design.md` §1; `future_architecture.md` |
| Finding fields: variable, value, extraction status, review status, timestamps | `Finding` model | all processing/review tests |
| Reviewers accept/reject independently | `POST /findings/{id}/review/` | `test_batch_api.py::test_finding_accept_and_reject`, `test_review_service.py` |
| Review safe against concurrent updates | `select_for_update()` + idempotent-same-decision / conflict-on-different-decision | `test_review_service.py::test_second_reviewer_with_different_action_raises_conflict`, `::test_repeating_the_same_action_is_idempotent`, `tests_integration::test_concurrent_reviewers_only_one_decision_wins` |
| No editing of findings (future scope) | No edit endpoint exists | n/a (absence is the implementation) |
| Batch tracking: totals, pending/processing/completed/failed, finding totals/accepted/rejected/pending | `BatchSerializer`, `BatchSummaryView`/`BatchSummarySerializer` | `test_batch_api.py::test_batch_summary_endpoint` |
| Batch status correctly reflects document statuses | `finalize_batch_status_if_done` | `test_batch_aggregation.py` (4 tests), `tests_integration::test_concurrent_batch_finalization_converges_to_correct_status` |
| Handle concurrent completion/retries without corrupting counters/status | Computed (not stored) counters; `select_for_update` on the one real mutable field (`Batch.status`) | `test_batch_aggregation.py::test_finalize_is_idempotent_and_terminal_status_never_flaps`, `tests_integration::test_select_for_update_actually_serializes_batch_finalization` |
| Clear state transitions (batch & document) | `design.md` §3 + Mermaid diagrams in `architecture_diagram.md` | — |
| Data model: UUID PKs, FKs, indexes, unique constraints, status choices, timestamps, deletion behaviour | `batches/models.py` | `batches/migrations/0001_initial.py` |
| API design: list/detail/documents/review/summary endpoints | `batches/urls.py`, `batches/views.py` | full `test_batch_api.py` |
| Request validation, serializers, status codes, pagination, error responses, logging, docs | DRF serializers + `exceptions.api_exception_handler` + `PageNumberPagination` + structured logging + drf-spectacular | `test_batch_api.py` (status codes throughout); `/api/docs/` manually verified (see below) |
| DB transactions used appropriately | `transaction.atomic()` in batch creation, document claim, review, finalization | throughout |
| Avoid N+1 queries | `annotate_document_counts` (conditional aggregation for lists), `Prefetch` on document→findings | `views.py` comments; verified manually via Docker logs (no per-row query loops) |
| Docker: Dockerfile, compose, requirements, `.env.example`, migrations, Celery config, README | all present | `docker compose up --build` run end-to-end during this submission (see README "Quick start" — a real upload → process → review round-trip was executed against it) |

## Part 1 — Testing

| Required test | File |
|---|---|
| Successful ZIP upload | `test_batch_api.py::test_successful_zip_upload_creates_batch_and_documents` |
| Invalid ZIP | `test_batch_api.py::test_invalid_zip_returns_400`, `test_zip_validation.py::test_not_a_zip_file_is_rejected` |
| Empty ZIP | `test_zip_validation.py::test_empty_zip_is_rejected` |
| More than 1,000 documents | `test_zip_validation.py::test_too_many_documents_is_rejected`, `test_batch_api.py::test_more_than_max_documents_rejected` |
| Document exceeding 15MB | `test_zip_validation.py::test_document_exceeding_size_limit_is_rejected`, `test_batch_api.py::test_document_exceeding_size_limit_rejected` |
| ZIP path traversal | `test_zip_validation.py::test_path_traversal_is_rejected` |
| Invalid variables | `test_batch_api.py::test_invalid_variables_returns_400`, `::test_empty_variables_list_returns_400` |
| Successful extraction | `test_document_processing.py::test_successful_extraction_creates_findings_and_completes_document` |
| Failed extraction | `test_document_processing.py::test_permanent_extraction_failure_marks_document_failed_without_retry` |
| Retry behavior | `test_document_processing.py::test_transient_extraction_failure_retries_with_backoff`, `::test_transient_failures_exhausting_retries_marks_document_permanently_failed` |
| Duplicate task execution | `test_document_processing.py::test_duplicate_task_execution_does_not_duplicate_findings`, `tests_integration::test_concurrent_duplicate_task_delivery_processes_document_exactly_once` |
| Duplicate findings prevention | `test_document_processing.py::test_finding_unique_constraint_prevents_duplicate_rows_even_on_direct_insert` |
| Concurrent processing | `tests_integration/test_concurrency.py` (real OS threads + real Postgres) |
| Finding acceptance | `test_review_service.py::test_accept_finding`, `test_batch_api.py::test_finding_accept_and_reject` |
| Finding rejection | `test_review_service.py::test_reject_finding` |
| Concurrent review conflicts | `test_review_service.py::test_second_reviewer_with_different_action_raises_conflict`, `tests_integration::test_concurrent_reviewers_only_one_decision_wins` |
| Batch status aggregation | `test_batch_aggregation.py` |
| Recovery of stuck documents | `test_recovery.py` (4 tests) |

**All 52 tests pass** (48 unit + 4 real-concurrency integration) — run as
described in the README. The concurrency tests are genuine (real threads,
real Postgres `select_for_update()` locking), not mocked — per the
assignment's explicit instruction not to claim concurrency tests pass
unless they actually execute successfully.

## Part 2 — Production Issue Case Study

All seven scenarios covered in `production_issue_case_study.md`, each
with causes / investigation / immediate mitigation / permanent
remediation / risks / assumptions, plus SQL examples, a circuit-breaker
pseudocode sketch, and a summary table.

## Part 3 — Future Architecture

Covered in `future_architecture.md`: real OCR/LLM providers, editing
findings, audit history, multiple reviewers/roles, S3 storage, higher
volume/distributed workers, additional formats/extraction rules — each
stating what's implemented today vs. proposed.

## Deliverables

| Deliverable | Location |
|---|---|
| Source code | this repository |
| Tests | `batches/tests/`, `tests_integration/` |
| README | `README.md` |
| Design document | `docs/design.md` |
| Assumptions and trade-offs | `docs/assumptions_and_tradeoffs.md` |
| Known limitations | `docs/known_limitations.md` |
| Production issue case study | `docs/production_issue_case_study.md` |
| Architecture diagram | `docs/architecture_diagram.md` (Mermaid: component, sequence, state diagrams) |
| API examples (curl) | `README.md` "API usage (curl)" |
| Final submission ZIP | built by `scripts/build_submission_zip.sh` (see README) |
