# Robot Black Box engineering walkthrough

Open `run-002` in the [offline replay](../Robot_Black_Box_Demo.html) and inspect the 15-reading IMU gap. Expand **Cited readings** and jump to the two observations that bracket the gap. Then trace how a queued run reaches the same explorer.

## Why can a worker retry without overwriting the result?

Sketch the job row with `state`, `attempts`, `lease_owner`, and `lease_until`. PostgreSQL gives one worker a claim in a short `FOR UPDATE SKIP LOCKED` transaction. MuJoCo runs after that transaction commits. If the worker stops, a subsequent claim replaces the expired lease and increments the attempt. A result write must match the owner and current attempt and pass the database-clock expiry check after acquiring the row lock. A failed job can exhaust its attempts, so the guarantee is **at most one accepted result** for each job.

**Follow-up.** A fixed lease must accommodate expected execution time. The demo has configurable leases and a retry cap. An unpredictable long-running workload would benefit from a heartbeat and explicit cancellation behavior.

## What if ingestion committed and the HTTP response got lost?

Draw the simulation result and outbox insert inside one transaction. The publisher claims the outbox row separately and posts the same recording and run ID. A lost response leaves the outbox eligible for retry. The ingestion API verifies that the retried content matches the persisted run and returns `200`. A conflicting payload returns `409` and becomes a terminal delivery failure. The successful receipt also queues one incident summary for that recording in its acknowledgment transaction.

**Follow-up.** The request can be sent more than once. The durable recording is created once because the ingestion contract checks identity and content. The integration tests inject a lost receipt and exercise a retry.

## Why did PostgreSQL COPY help?

The original `executemany` path executed an insert for each sample. `COPY` streams the rows in one database operation and runs inside the same transaction as the run insert. The database still applies constraints and maintains indexes. The test suite verifies that a partial failure rolls back both the run and its samples and that competing first writers preserve the winning recording.

At 200 clients, the optimized path still queued requests. Increasing the connection pool and changing API process count separately both improved the measured workload. The next test is two API workers under a fixed database connection budget, with a bounded admission limit and measurements for throughput, tail latency, and rejected requests. [Diagnostic results](../projects/ingestion_load_lab/BOTTLENECK.md)

## What exactly does the AI decide?

Code extracts faults from canonical channel names, sequence numbers, and arrival times. The model gets structured observations and returns a strict list of claims with reading IDs. Every value and citation must match a computed finding. Extra, changed, or missing claims force a rule fallback. The published prose uses a renderer that can express only accepted structured claims. With insufficient observations, the system reports that it cannot assess the capture.

**Follow-up.** The rule baseline already solves the controlled benchmark. The model can select ordering and emphasis, and this experiment checks if it can do that reliably under the same factual contract. Read the real-model report separately from the deterministic CI fixture. [Applied AI evaluation](../projects/incident_summaries/)
