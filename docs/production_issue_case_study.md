# Production Issue Case Study (Part 2)

**Scenario:** the contract document-processing application (as designed in
`design.md`) is in production. Ops reports seven symptoms. For each: likely
causes, how to validate each cause, immediate mitigation, permanent fix,
risks of the fix, and assumptions made. A cause-and-remediation summary
table is at the end.

Throughout, "investigate" assumes basic production observability exists:
Celery's own logs/events, Postgres's `pg_stat_activity` / `pg_stat_statements`,
and *some* metrics backend (Prometheus via `celery-prometheus-exporter` or
similar, or whatever APM is already in place — Flower is assumed available
for queue/worker visibility unless stated otherwise).

---

## 1. Large batches are taking much longer to complete

### Possible causes
- **Worker pool undersized** for the queue depth: fixed
  `CELERY_WORKER_CONCURRENCY` doesn't scale with the number of large
  batches uploaded concurrently by different users.
- **Head-of-line blocking** from slow documents (large files, or ones
  hitting retries) occupying worker slots while the rest of the batch's
  (fast) documents wait behind them in the same queue.
- **Extraction provider latency increase** (see issue #3) — if every
  document's processing time went up, large batches feel it `N×` more
  than small ones.
- **Database contention** from concurrent batches writing findings /
  updating document status (see issue #5) serializing work that should
  be parallel.
- **Prefetch misconfiguration**: `worker_prefetch_multiplier` too high
  means one worker hoards many tasks from the queue while sitting idle on
  a slow one, starving other workers that are actually free.

### How to investigate
- **Queue depth and latency**: `celery -A config inspect active_queues`
  / Flower's queue view, or `LLEN` on the Redis list backing the queue;
  track depth over time, not just a point-in-time snapshot.
- **Task duration percentiles**: emit a histogram metric
  (`process_document_task.duration_seconds`) from inside the task (or via
  Celery's `task_prerun`/`task_postrun` signals) and look at p50 vs p99 —
  a fat tail means a few documents are dominating wall-clock time, not an
  across-the-board slowdown.
  ```python
  @task_postrun.connect
  def _record_duration(task_id, task, state, **kwargs):
      ...  # push (task.name, duration, state) to your metrics backend
  ```
- **Worker utilization**: `celery -A config inspect stats` for
  `pool.max-concurrency` vs how many are actually busy; if workers are
  idle while the queue is deep, it's a dispatch/prefetch problem, not a
  capacity problem.
- **Correlate with batch size**: query `total_documents` vs wall-clock
  time-to-`COMPLETED` across recent batches —
  ```sql
  SELECT total_documents,
         EXTRACT(EPOCH FROM (updated_at - created_at)) AS seconds_to_complete
  FROM batches_batch
  WHERE status IN ('completed', 'completed_with_errors')
  ORDER BY created_at DESC LIMIT 100;
  ```
  If seconds-to-complete scales worse than linearly with `total_documents`,
  suspect contention (issue #5), not just raw throughput.

### Immediate mitigation
- Scale out worker replicas horizontally (`docker compose up --scale worker=N`
  / add Kubernetes-style replicas if already orchestrated) — safe, Celery
  workers are stateless and idempotent processing makes this a pure
  throughput lever.
- Lower `worker_prefetch_multiplier` to 1 (already our default — see
  `config/settings.py`) if it's found higher: stops one worker from
  hoarding tasks while others starve.
- If one specific batch is pathological (e.g. a retry storm on a handful
  of documents), temporarily raise that batch's documents' priority down
  / route to a dedicated low-priority queue so it doesn't starve other
  batches (`task_routes` + a second queue).

### Permanent remediation
- **Dedicated queues by priority or tenant** (`task_routes` in Celery) so
  one large or pathological batch can't starve smaller ones sharing the
  same worker pool.
- **Autoscaling workers** on queue depth (e.g. KEDA on Kubernetes scaling
  on Redis list length, or a simple cron-based scale policy) rather than a
  fixed replica count.
- **Split very large batches into sub-batches internally** at ingestion
  (still one logical `Batch` row for the user-facing API, but dispatch in
  waves) if a single batch's 1,000 documents routinely overwhelm available
  concurrency — lets other batches interleave instead of queueing fully
  behind one giant batch.

### Risks / side effects
- Horizontal scaling increases DB connection count — must be paired with
  connection pooling (PgBouncer) or you trade a worker-capacity problem
  for a DB-connection-exhaustion problem (see issue #5).
- Priority queues can starve low-priority batches indefinitely under
  sustained high-priority load — needs a fairness mechanism (e.g. weighted
  round-robin or an aging priority boost) if used.

### Assumptions
- Workers are stateless and horizontally scalable as-is (true for this
  design — no in-process state beyond what's in Postgres/Redis).
- The extraction provider itself isn't the bottleneck (that's issue #3;
  if it is, scaling workers just produces more concurrent calls hitting
  the same provider-side limit).

---

## 2. Documents remaining in processing indefinitely

### Possible causes
- **Worker crash after claim, before completion**, in a way `acks_late`
  doesn't catch — e.g. the broker connection itself drops (network
  partition) rather than the worker process dying, so the broker never
  learns the task needs redelivery.
- **Celery task hung** inside the extraction call with no `time_limit`
  enforced (or one set too high) — a provider that never times out on its
  own blocks the worker slot forever.
- **The recovery sweep isn't running** — Beat down, or
  `recover_stuck_documents` erroring silently.
- **`processing_started_at` never set** due to a bug, so the recovery
  sweep's staleness query (`processing_started_at < cutoff`) never
  matches it (a row with `NULL` there is invisible to a `<` comparison).

### How to investigate
- Direct SQL — the single most useful query for this issue:
  ```sql
  SELECT id, batch_id, original_filename, attempt_count, processing_started_at,
         now() - processing_started_at AS stuck_for
  FROM batches_document
  WHERE status = 'processing'
  ORDER BY processing_started_at ASC
  LIMIT 50;
  ```
  Any row with `stuck_for` well past `CELERY_TASK_TIME_LIMIT` is a
  confirmed stuck document, not just a slow one.
- Check Beat is actually alive and its last run:
  `celery -A config inspect scheduled`, or check the `beat` container's
  own logs/heartbeat; a silently-dead Beat process is indistinguishable
  from "no stuck documents" if you only ever check Document rows (there's
  nothing re-queuing them).
- Check for the `NULL processing_started_at` bug specifically:
  ```sql
  SELECT count(*) FROM batches_document WHERE status = 'processing' AND processing_started_at IS NULL;
  ```
- Cross-reference with Celery's own event log /
  `celery -A config inspect active` to see whether a task for that
  document ID is actually still running *somewhere*, or whether it's
  truly orphaned (no active task, but DB says `PROCESSING`) — the latter
  confirms worker-loss rather than "just slow."

### Immediate mitigation
- Run `python manage.py recover_stuck_documents` by hand immediately to
  clear the current backlog.
- If Beat is down, restart it — that alone resumes the automatic sweep.
- For a document confirmed hung mid-extraction-call with no time limit
  enforced, that worker process may need a manual restart to free the
  slot (`celery -A config control shutdown` / orchestrator restart) — only
  after confirming it's genuinely stuck, not slow.

### Permanent remediation
- **Enforce `time_limit`/`soft_time_limit` on every task** (already
  configured — this becomes "make sure it's never accidentally
  overridden higher than the recovery threshold warrants").
- **Alert on the recovery sweep itself**, not just on stuck documents:
  a metric/log line for `{requeued, permanently_failed}` counts from
  every sweep run, with an alert if `requeued` is 0 for an unusually long
  stretch *while* the stuck-document query above is non-empty — that
  combination means the sweep isn't running or isn't finding what it
  should.
- **Always set `processing_started_at` in the same write that sets
  `status=PROCESSING`** (already true by construction in
  `claim_document_for_processing` — guard this with a test, and consider
  a DB check constraint: `CHECK (status != 'processing' OR processing_started_at IS NOT NULL)`).
- **Dead-letter handling**: once `attempt_count` exceeds the cap during
  recovery, the document is marked `FAILED` rather than looping forever
  (already implemented) — the permanent fix here is making sure that
  dead-lettered documents are *visible* (a dashboard/alert on
  `Document.objects.filter(status=FAILED).count()` trending up), not just
  swallowed.

### Risks / side effects
- Resetting a "stuck" document back to `PENDING` and re-enqueuing while
  it is in fact still being processed by a slow-but-alive worker causes
  genuine duplicate processing — mitigated by setting
  `STUCK_PROCESSING_THRESHOLD_MINUTES` comfortably above
  `CELERY_TASK_TIME_LIMIT` (it already is, by default: 15 min vs 90s), but
  this is a real trade-off between "recover fast" and "never double-process."
- Restarting a worker to free a hung task loses any in-progress work
  cleanly only because the DB transaction for that document hasn't
  committed — safe here by design (no partial-commit state to clean up).

### Assumptions
- Celery Beat and `recover_stuck_documents` are themselves monitored (if
  the monitoring system is also down, this whole category of remediation
  obviously can't run — out of scope for the app itself to self-heal that).

---

## 3. Extraction service experiencing increased timeouts

### Possible causes
- **Provider-side degradation** (real OCR/LLM backend under load,
  rate-limiting, or an incident on their end).
- **No circuit breaker**: every task keeps calling the degraded provider
  at full rate, which (a) doesn't give it room to recover and (b) burns
  worker time on calls that are likely to fail anyway.
- **Retry storm amplifying load**: if many documents fail around the same
  time, their retries (especially without jitter) can cluster and hit the
  provider in synchronized waves, making the degradation worse.
- **Network/DNS issues** between workers and the provider, distinct from
  the provider itself being slow.
- **Timeout value too aggressive** relative to the provider's real p99
  latency under normal (not degraded) load — "timeouts increasing" could
  partly be a measurement artifact of a too-tight `soft_time_limit`
  rather than the provider actually getting slower.

### How to investigate
- **Separate "provider is slow" from "worker can't reach provider"**:
  look at the actual exception class/message recorded in
  `Document.error_message` — a `TransientExtractionError` wrapping a real
  timeout vs. a connection error are different root causes.
  ```sql
  SELECT error_message, count(*)
  FROM batches_document
  WHERE status = 'failed' AND updated_at > now() - interval '1 hour'
  GROUP BY error_message
  ORDER BY count(*) DESC;
  ```
- **Task duration percentiles for `process_document_task` over time** —
  if p50 is normal but p99 has spiked, it's tail latency / occasional
  provider slowness, not a uniform slowdown; if the whole distribution
  shifted, it's systemic.
- **Retry rate over time** — a metric for "retry countdown scheduled"
  events; a sudden spike confirms a retry storm, and whether retries are
  clustering can be seen by plotting retry timestamps (jitter should
  smear them; a comb pattern means jitter isn't working — check
  `retry_jitter=True` is actually in effect and `retry_backoff_max` isn't
  so low that jitter can't spread attempts out).
- Check the provider's own status page / support channel if external.

### Immediate mitigation
- **Reduce concurrency temporarily** (lower `CELERY_WORKER_CONCURRENCY`
  or pause a subset of workers) so the degraded provider isn't being
  hammered by the same request volume that was fine when it was healthy —
  counter-intuitive but often the fastest way to let a struggling
  downstream recover.
- **Widen `soft_time_limit`/provider call timeout temporarily** if
  investigation shows the provider is just slower, not actually failing —
  better to wait longer and succeed than time out and retry, which only
  adds more load.
- **Pause the queue** for this task type entirely
  (`celery -A config control cancel_consumer <queue>` or just stop workers
  consuming it) if the provider is confirmed down, rather than let every
  retry fail against a dead service.

### Permanent remediation
- **Circuit breaker around the extraction call**: track a rolling
  failure rate per time window; once it crosses a threshold, short-circuit
  new calls (fail fast as `TransientExtractionError` without even calling
  the provider) for a cooldown period, then half-open to test recovery.
  Pseudocode:
  ```python
  class ExtractionCircuitBreaker:
      def call(self, fn, *a, **kw):
          if self.state == "OPEN" and not self._cooldown_elapsed():
              raise TransientExtractionError("circuit open")
          try:
              result = fn(*a, **kw)
              self._record_success()
              return result
          except TransientExtractionError:
              self._record_failure()
              if self._failure_rate() > self.threshold:
                  self.state = "OPEN"
              raise
  ```
  This is a genuine architecture addition (not in the current
  `ExtractionService` interface) — slots in as a decorator around
  whichever concrete `ExtractionService` is configured.
- **Confirm exponential backoff + jitter is tuned for the provider's
  actual recovery characteristics** — `retry_backoff_max` too low means
  retries never spread out enough to avoid synchronized storms;
  `max_retries` too high means a genuinely dead provider still gets
  hammered for a long time before documents dead-letter.
- **Provider-side rate limiting / backpressure**: if the provider exposes
  a `429`/`Retry-After`, honor it explicitly rather than relying on the
  same flat backoff used for other transient errors.

### Risks / side effects
- A circuit breaker that opens too eagerly turns a brief blip into a full
  processing outage for everything behind it — tune the threshold/cooldown
  conservatively and alert when it opens, don't let it fail silently.
- Reducing concurrency to protect a struggling provider directly makes
  issue #1 ("batches taking longer") worse in the short term — this is a
  genuine trade-off, not a free fix, and should be communicated as such
  (and reverted once the provider recovers).

### Assumptions
- The provider's failures are genuinely transient (the premise behind
  retrying at all) — if the provider is returning a *permanent* rejection
  dressed up as a timeout (e.g. a malformed-request 400 that looks like a
  timeout to a naive client), retries won't help and the error
  classification in `ExtractionService` needs fixing instead.

---

## 4. Documents being processed more than once

### Possible causes
- **Genuine at-least-once redelivery** (expected, by design — see
  `design.md` §6) racing the claim logic: if the `claim_document_for_processing`
  lock/status-check were missing or buggy, two concurrent deliveries would
  both extract and both write findings.
- **The recovery sweep requeuing a document that is not actually stuck**
  — e.g. `STUCK_PROCESSING_THRESHOLD_MINUTES` set too low relative to
  genuine (not hung) processing time for large documents, causing the
  sweep to "rescue" documents that were merely slow and still being
  worked on by a live worker.
- **Manual re-triggering** (an ops engineer or a script calling
  `process_document_task.delay()` again for documents believed stuck,
  without going through the recovery service's checks).
- **A bug in the idempotency key / unique constraint** — e.g. if
  `Finding`'s unique constraint were ever dropped in a migration, or if
  extraction were accidentally keyed by something other than
  `(document, variable_name)`.

### How to investigate
- **The unique constraint itself is the ground truth** — if it's in
  place and enforced, duplicate *findings* are structurally impossible;
  so first confirm it actually exists in production:
  ```sql
  SELECT conname, conrelid::regclass
  FROM pg_constraint
  WHERE conname = 'uniq_finding_document_variable';
  ```
  If this query returns nothing, that's the root cause, full stop — a
  migration was skipped or the constraint was dropped.
- **If the constraint exists**, "processed more than once" means
  *extraction ran twice* (wasted provider calls / cost) even though
  *findings* didn't duplicate — check for this via
  `Document.attempt_count > 1` on completed documents and correlate
  timestamps:
  ```sql
  SELECT id, attempt_count, processing_started_at, updated_at
  FROM batches_document
  WHERE status = 'completed' AND attempt_count > 1
  ORDER BY updated_at DESC LIMIT 50;
  ```
- **Check for overlapping claims**: look for two `process_document_task`
  Celery events (`task-started`) for the same `document_id` with start
  times close together — confirms a true concurrent-delivery race rather
  than a sequential retry.
- **Check recovery sweep requeue logs** around the same time window —
  did `recover_stuck_documents` requeue this exact document, and was it
  actually still within its normal processing time when it did?

### Immediate mitigation
- If the unique constraint is confirmed missing, **add it immediately**
  (as a `CONCURRENTLY`-built unique index to avoid locking the table, then
  promote to a constraint) — this alone stops any *further* duplicate
  findings, even before root-causing why it was missing.
  ```sql
  CREATE UNIQUE INDEX CONCURRENTLY uniq_finding_document_variable
    ON batches_finding (document_id, variable_name);
  ALTER TABLE batches_finding
    ADD CONSTRAINT uniq_finding_document_variable
    UNIQUE USING INDEX uniq_finding_document_variable;
  ```
- If it's the recovery threshold being too aggressive, raise
  `STUCK_PROCESSING_THRESHOLD_MINUTES` immediately to stop further
  false-positive rescues.
- Deduplicate any already-created duplicate `Finding` rows (only possible
  if the constraint was indeed missing) by keeping the most recent per
  `(document, variable_name)` before re-adding the constraint:
  ```sql
  DELETE FROM batches_finding f
  USING batches_finding f2
  WHERE f.document_id = f2.document_id
    AND f.variable_name = f2.variable_name
    AND f.created_at < f2.created_at;
  ```

### Permanent remediation
- **Make the unique constraint's presence a release gate**: a migration
  check / startup assertion that fails loudly if expected constraints
  are absent, rather than discovering it via a support ticket.
- **Tune recovery thresholds from real p99 processing time**, not a
  guess — pull `processing_started_at` → `updated_at` deltas for
  genuinely completed documents and set `STUCK_PROCESSING_THRESHOLD_MINUTES`
  several multiples above the observed p99, not the p50.
- **Idempotency key on the extraction call itself**, if the real provider
  supports one (many LLM/OCR APIs do, or can be wrapped with one): pass
  `(document_id, attempt_count)` or a stable hash as an idempotency key so
  that even a duplicate *call* (not just duplicate DB writes) is
  deduplicated provider-side, saving the wasted cost/latency of a second
  real extraction even when our own claim logic already prevents it from
  mattering for correctness.

### Risks / side effects
- Adding a unique index concurrently on a large table is non-blocking but
  can fail (and needs re-running) if concurrent writes violate the
  constraint mid-build — the dedup step above must run first.
- Raising the recovery threshold delays genuine recovery of truly-stuck
  documents (trade-off against issue #2) — pick the threshold from
  evidence (p99 processing time), not fear.

### Assumptions
- "Processed more than once" is interpreted as the provider/extraction
  logic running twice, not as a user seeing duplicate findings in the UI
  — that's issue #7, with a different (and in this design, structurally
  prevented) cause.

---

## 5. Database showing increased load

### Possible causes
- **Missing or unused indexes** forcing sequential scans on hot queries
  (status aggregations, recovery sweep's staleness queries, review
  lookups).
- **Connection exhaustion / no pooling**: each worker process holding a
  long-lived connection, multiplied by worker count × replica count,
  approaching or exceeding `max_connections`; new connections then queue
  or fail, which *looks like* load but is really connection-level
  contention.
- **Lock contention** from `select_for_update()` calls (batch
  finalization, document claim, review) serializing more than intended —
  e.g. if finalization were (incorrectly) locking at the batch level for
  every document completion instead of only at the final one.
- **N+1 queries** from a code path that regressed (e.g. someone later
  added a feature that loops over documents and queries findings per
  document instead of using `prefetch_related`).
- **Table bloat / missing `VACUUM`** on high-churn tables (`Document`,
  `Finding` get many status updates) — autovacuum falling behind
  increases both I/O and planner cost.

### How to investigate
- **`pg_stat_activity`** for what's actually running and for how long:
  ```sql
  SELECT pid, state, wait_event_type, wait_event, query, now() - query_start AS running_for
  FROM pg_stat_activity
  WHERE datname = current_database() AND state != 'idle'
  ORDER BY running_for DESC;
  ```
  A large number of rows with `wait_event_type = 'Lock'` confirms
  contention, not raw query cost.
- **`pg_stat_statements`** (if enabled) for the actual top queries by
  total time / calls — confirms whether it's one hot query path or
  broad load:
  ```sql
  SELECT query, calls, total_exec_time, mean_exec_time, rows
  FROM pg_stat_statements
  ORDER BY total_exec_time DESC LIMIT 20;
  ```
- **Index usage**: confirm the indexes this design relies on
  (`(batch, status)`, `(status, processing_started_at)`,
  `(status, created_at)`, the two unique constraints) are actually present
  and used:
  ```sql
  SELECT indexrelname, idx_scan, idx_tup_read
  FROM pg_stat_user_indexes
  WHERE relname IN ('batches_document', 'batches_finding');
  ```
  `idx_scan = 0` on an index that should be hit constantly is a red flag
  (either dead code path, or the planner is choosing a seq scan instead —
  check `EXPLAIN ANALYZE` on the actual query).
- **Connection count vs `max_connections`**:
  ```sql
  SELECT count(*), state FROM pg_stat_activity GROUP BY state;
  SHOW max_connections;
  ```
- **Autovacuum lag**:
  ```sql
  SELECT relname, n_dead_tup, last_autovacuum
  FROM pg_stat_user_tables
  WHERE relname IN ('batches_document', 'batches_finding')
  ORDER BY n_dead_tup DESC;
  ```

### Immediate mitigation
- If connection-count driven: **reduce worker concurrency temporarily**
  or restart workers to drop stale connections, buying headroom.
- If lock-contention driven: identify and, if safe, terminate a genuinely
  stuck/long-held lock holder (`pg_terminate_backend(pid)`) — only after
  confirming it's not mid-legitimate-write.
- If one query is dominating (`pg_stat_statements` shows a clear
  outlier): add a `LIMIT`/narrow the query in question as a hotfix while
  a proper index/rewrite is prepared.

### Permanent remediation
- **Connection pooling** (PgBouncer in `transaction` pooling mode) in
  front of Postgres so worker/web replica count scales without each
  needing its own backend connection — this is the standard fix once
  replica count × `CONN_MAX_AGE` starts approaching `max_connections`.
- **Confirm and tune indexes** from real `EXPLAIN ANALYZE` output on the
  actual hot queries (status aggregation, recovery sweep, review) rather
  than assuming the ones in `models.py` are suffile — add composite
  indexes to match real query predicates if they diverge.
- **Tune autovacuum** on high-churn tables specifically
  (`autovacuum_vacuum_scale_factor` lowered for `batches_document` /
  `batches_finding` via `ALTER TABLE ... SET (autovacuum_vacuum_scale_factor = ...)`)
  rather than relying on cluster-wide defaults.
- **Read replicas for read-heavy endpoints** (batch list/summary, which
  are pure reads) if write load on the primary is the actual constraint —
  only worth it once connection pooling and indexing are confirmed
  insufficient on their own.

### Risks / side effects
- PgBouncer in `transaction` pooling mode breaks session-level features
  (advisory locks held across statements, `SET` session variables) —
  audit for any such usage before adopting (this codebase doesn't use
  any, but a future feature might).
- Read replicas introduce replication lag — a batch summary read
  immediately after a write could show stale counts; acceptable for a
  dashboard, not for anything that must read-your-own-write (e.g. the
  upload response itself must stay against the primary).

### Assumptions
- The load increase correlates with increased batch volume / size, not a
  regression in a specific recent deploy — if it's the latter,
  `git bisect`-style correlation with deploy timestamps is the faster
  path to root cause than any of the above.

---

## 6. Batch-level status not matching individual document statuses

### Possible causes
- **`finalize_batch_status_if_done` not being called** on some code path
  that marks a document terminal — e.g. a manual admin action or a
  one-off script that sets `Document.status = FAILED` directly without
  going through `document_service.mark_document_failed_permanently`
  (which is what triggers finalization).
- **Race condition if the lock were ever removed/bypassed**: two workers
  finalizing concurrently without `select_for_update()` could both read
  "not done yet" and never finalize, or both read "done" and double-log
  (harmless) but in a buggier version without the lock could also
  corrupt the decision.
- **A document stuck at `PROCESSING`/`PENDING` indefinitely** (issue #2)
  — the batch is, correctly, not yet finalized, but from an operator's
  view "batch says processing, but 999/1000 documents are done" looks
  like a mismatch when it's actually just issue #2 wearing a different
  hat.
- **Stale cached read**: if a caching layer were ever added in front of
  the batch-detail endpoint (not present today, but a plausible future
  addition) serving a stale aggregate after documents changed.

### How to investigate
- **Direct comparison query** — the fastest way to confirm an actual
  mismatch vs. a UI/caching illusion:
  ```sql
  SELECT b.id, b.status,
         count(*) FILTER (WHERE d.status IN ('pending','processing')) AS unfinished,
         count(*) FILTER (WHERE d.status = 'failed') AS failed
  FROM batches_batch b
  JOIN batches_document d ON d.batch_id = b.id
  GROUP BY b.id, b.status
  HAVING (b.status = 'processing' AND count(*) FILTER (WHERE d.status IN ('pending','processing')) = 0)
      OR (b.status IN ('completed','completed_with_errors') AND count(*) FILTER (WHERE d.status IN ('pending','processing')) > 0);
  ```
  Any row returned here is a confirmed, genuine mismatch (batch status
  disagrees with the documents that determine it) — not just a timing
  illusion.
- Check whether `finalize_batch_status_if_done` was ever called for that
  batch — grep logs for `batch_finalized batch_id=<id>`; its absence for
  a batch whose documents are all terminal confirms the "never called"
  cause.
- Rule out issue #2 first: if the "unfinished" documents really are
  `PENDING`/`PROCESSING`, the batch status is *correct* and the apparent
  mismatch is actually issue #2.

### Immediate mitigation
- Manually run `finalize_batch_status_if_done(batch_id)` for any batch
  confirmed stuck by the query above — safe and idempotent by design.
- If caused by a direct/manual status write bypassing the service layer,
  **stop doing that** (revert the manual change path) immediately; it's
  a process fix, not a code fix, if that's the actual cause.

### Permanent remediation
- **Make `finalize_batch_status_if_done` the only path that sets a
  terminal document status** calls through — i.e. ensure no code (admin
  action, management command, future feature) ever sets
  `Document.status` to a terminal value without also calling it. A
  Django model `save()` override or a signal
  (`post_save` on `Document` checking for a transition into a terminal
  status) would make this structurally guaranteed rather than
  convention-dependent — worth adding once there's more than one call
  site that terminates a document.
- **A periodic reconciliation job** (distinct from the stuck-document
  recovery sweep) that runs the mismatch query above on a schedule and
  self-heals (calls `finalize_batch_status_if_done` for every batch it
  finds) as a safety net against any future code path that misses the
  call — cheap insurance given the query is a single indexed aggregation
  per batch.
- **Alert on reconciliation findings** — zero mismatches found is the
  expected steady state; any non-zero count on a given run is worth a
  page, since it means some code path is bypassing the intended
  finalization flow.

### Risks / side effects
- A signal-based "always finalize on terminal transition" approach can
  mask bugs instead of surfacing them (silently papering over whatever
  code path forgot to call it) — pair it with the reconciliation job's
  alerting so the underlying bypass is still visible, even though its
  symptom is auto-healed.

### Assumptions
- All current code paths that terminate a document do go through
  `document_service` (true today — `mark_document_failed_permanently`
  and `_mark_completed` are the only two call sites, and both call
  `finalize_batch_status_if_done`). The risk above is about *future*
  code, not a currently-known gap.

---

## 7. Reviewers seeing missing, duplicate, or inconsistent findings

### Possible causes
- **"Duplicate" findings**: structurally prevented by
  `UniqueConstraint(document, variable_name)` — if seen, this is the same
  root cause as issue #4 (constraint missing/bypassed), investigated
  there.
- **"Missing" findings**: a document stuck in `PROCESSING`/`PENDING`
  (issue #2) simply hasn't produced findings yet — reviewers see an
  incomplete set and read it as "missing" rather than "not done." Also
  possible: a document `FAILED` before extracting all variables (e.g.
  `PermanentExtractionError` on variable 2 of 4) legitimately has fewer
  findings than `len(batch.variables)` — that's correct behavior, not a
  bug, but needs to be distinguishable in the UI/API from a real gap.
- **"Inconsistent"**: a reviewer polling the document-detail endpoint
  mid-processing sees a different finding set on each refresh as
  extraction completes incrementally — again expected async behavior,
  not corruption, but confusing without a clear "still processing"
  affordance.
- **Read-replica lag**, if one is in use (see issue #5's permanent fix) —
  a reviewer's read could lag behind a very recent write.
- **A genuine review-side race**: two reviewers' concurrent accept/reject
  requests not actually being serialized (if `select_for_update()` were
  ever removed) could let a "lost update" make a finding's `review_status`
  reflect only one of the two decisions silently, with the loser never
  told their action didn't stick (today, the loser gets an explicit `409`
  instead — this is only a risk if that logic regresses).

### How to investigate
- **For "missing"**: cross-reference the document's own status before
  concluding anything's wrong —
  ```sql
  SELECT d.id, d.status, d.error_message,
         array_agg(f.variable_name) AS variables_with_findings,
         b.variables AS requested_variables
  FROM batches_document d
  JOIN batches_batch b ON b.id = d.batch_id
  LEFT JOIN batches_finding f ON f.document_id = d.id
  WHERE d.id = '<document_id>'
  GROUP BY d.id, b.id;
  ```
  Compare `variables_with_findings` against `requested_variables`: a gap
  while `d.status = 'completed'` is a genuine bug (should be impossible —
  `run_extraction` only marks `COMPLETED` after writing every requested
  variable's finding); a gap while `status` is anything else is expected.
- **For "duplicate"**: see issue #4's investigation (constraint check).
- **For "inconsistent" / timing complaints**: check whether the reviewer's
  reports correlate with documents that were `PROCESSING` at the time
  they looked — if so, it's a UX/communication issue, not a data issue.
- **If a read replica is in play**: compare the same query against
  primary vs. replica for a specific recently-changed row to directly
  measure replication lag.

### Immediate mitigation
- For a reviewer-reported "missing" finding on a document that's actually
  still processing: communicate status clearly (nothing to fix in data);
  if the document is `FAILED` with a partial finding set, surface
  `error_message` so the reviewer understands why it's incomplete rather
  than assuming data loss.
- For a genuine duplicate (constraint-missing scenario): same remediation
  as issue #4.
- For a genuine lost-update (lock regression): same remediation as issue
  #8... (there is no #8; this maps back to re-verifying `select_for_update()`
  is in place in `review_service.review_finding`, same pattern as issue #4's
  constraint check).

### Permanent remediation
- **Make "processing" state visible in the API response**, not just
  inferable — the document-detail endpoint already returns
  `document.status` alongside `findings`, so the client-side fix is
  "don't label an in-progress document's partial finding list as final";
  this is a client/API-contract clarity fix, not a backend data fix, and
  is already technically possible with the current response shape (worth
  calling out in integration docs for whoever builds a reviewer UI against
  this API).
- **Never silently drop a variable that failed within an otherwise-successful
  extraction call** — today, `run_extraction` either writes findings for
  *all* requested (missing) variables or raises (all-or-nothing for a
  single extraction call); if the provider ever supports partial
  per-variable success, that needs its own `extraction_status` story
  (already modeled at the `Finding` level, `ExtractionStatus.FAILED` is
  available if the extraction interface is extended to support it) so a
  genuinely-failed variable is recorded, not just missing.
- **Reconciliation job** (same one as issue #6) double-checks
  `completed` documents have exactly `len(batch.variables)` findings with
  `extraction_status=SUCCESS` (or accounts for the ones recorded as
  `FAILED` per-variable, once that's supported) — catches this class of
  bug the same way it catches batch/document status drift.

### Risks / side effects
- Surfacing `error_message` to reviewers needs sanitization — don't leak
  internal exception details (stack traces, internal hostnames) to an
  end-user-facing review UI; the current `error_message` field is
  truncated and provider-message-only, but a real provider's error
  messages should be reviewed for what they might leak before being shown
  as-is.

### Assumptions
- No read replica is in use today (true for this submission's compose
  setup) — the replication-lag cause is included because it's the kind of
  thing that gets added later (see issue #5) and would otherwise be a
  surprising new source of this exact symptom.

---

## Cause-and-remediation summary table

| # | Symptom | Most likely cause | Immediate mitigation | Permanent remediation |
|---|---|---|---|---|
| 1 | Large batches slower | Worker pool undersized / head-of-line blocking / prefetch misconfig | Scale out workers; lower prefetch | Priority queues; queue-depth autoscaling; sub-batch waves |
| 2 | Documents stuck processing | Worker/broker-connection loss; Beat down; missing `processing_started_at` | Run recovery command by hand; restart Beat | Alert on sweep activity; DB check constraint; dead-letter visibility |
| 3 | Extraction timeouts rising | Provider degradation; retry storm; no circuit breaker | Reduce concurrency; widen timeout; pause queue | Circuit breaker; tuned backoff/jitter; honor provider rate limits |
| 4 | Documents processed twice | Missing/bypassed unique constraint; too-aggressive recovery threshold | Re-add constraint `CONCURRENTLY`; raise threshold | Release-gate constraint presence; tune threshold from real p99; provider idempotency key |
| 5 | DB load increased | Missing indexes; no connection pooling; lock contention; N+1 | Reduce concurrency; terminate stuck lock holder | PgBouncer; verified indexes from `EXPLAIN`; autovacuum tuning; read replicas |
| 6 | Batch/document status mismatch | Finalization bypassed by a non-standard code path | Manually re-run finalization for affected batch | Structural guard (signal/override) on terminal transitions; reconciliation job with alerting |
| 7 | Findings missing/duplicate/inconsistent | Mostly #2/#4's causes wearing a UI hat; genuinely missing only if a bug violates the all-or-nothing extraction write | Clarify status in response; apply #4's fix if genuine duplicate | API contract clarity on in-progress state; reconciliation job checks finding completeness |
