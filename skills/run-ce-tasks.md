---
name: club-run-ce-tasks
description: Run batches of independent ClubExpress operations with club's shared HTTP concurrency, spacing, and jitter limits.
---

# Run concurrent CE tasks

Use one `CETaskPool(options)` for the batch. Load `options` from the CLI/config
loader so configured credentials and limits are honored. A task is a callable
`operation(client, ...)`; submit it with `pool.submit(operation, ...)`, optionally
wrapped as `CETask(name, operation)`. Each worker owns its client/session.

`submit` returns a concurrent Future immediately. Collect using `as_completed`
and `future.result()`, or call `result(timeout=...)` to wait for one task. Handle
exceptions per result; do not silently present partial batches as complete.
Pool context exit waits for running work. Queued futures may be cancelled;
running requests finish or hit their request timeout.

`maxrequests` is the in-flight HTTP cap. `delay` is the minimum gap between request
starts, plus uniformly random extra time up to `jitter`, both decimal seconds.
Defaults: 8, 0.25, 0.25. They are global within a pool and cover login/redirects.
Use the supplied client's session; creating raw requests sessions bypasses limits.
Do not use streaming responses. Reconfigure the running limiter through
`pool.limiter.configure(...)`; worker count is fixed at construction.

Read events using `EventDetails(client).read(title, event_id=id, max_age_secs=...)`;
this avoids network traffic on valid cache hits and coalesces concurrent refreshes.
Do not share one raw client across threads or wait synchronously for another task
in the same saturated pool. Cache/token locks coordinate processes, but rate limits
are per pool/process: separate CLI processes do not share an HTTP request budget.

Only parallelize independent operations. Keep manager search + pagination serial
because server-side filter state is shared through session cookies. Preserve the
user's operation scope: an event-detail task reads View pages, never arbitrary
Actions-column links or registration postbacks.

See [README](../README.md#ce-task-pool-and-request-limits) for executable API examples.
