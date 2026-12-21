# ADR 0001 · Claim queue work with PostgreSQL row locks

**Status** Accepted

## Context

Several worker processes can poll for the same queued simulation. A claim must select and reserve one eligible job atomically. A worker must also be able to recover a job after its previous owner's lease expires.

## Decision

The claim statement selects one due or expired job ordered by `available_at` and `job_id`, using `FOR UPDATE SKIP LOCKED`. The statement increments the attempt number and records a worker ID and a database-clock deadline. The claim transaction commits before the worker starts MuJoCo. [Queue implementation](../../projects/simulation_queue/postgres_queue.py)

An attempt number is a fencing token. To accept a result, the database locks the job row and checks its running state, owner, attempt, and deadline. The deadline check uses `clock_timestamp()` after the row lock, because a completion can wait for the lock until its lease expires. Expired attempts can execute again. Only a currently authorized attempt can commit a result. [Real PostgreSQL integration tests](../../tests/test_postgres_queue.py)

## Alternatives

| Option | Tradeoff |
| --- | --- |
| Wait for the oldest eligible row with plain `FOR UPDATE` | Contending workers can wait behind that row even when later work is free. |
| Select a candidate, then issue a separate update | A conditional update can make this safe, but competing workers can repeatedly select and lose the same candidate. It takes more round trips. |
| Put jobs in a separate broker | Gives queue-specific delivery features and adds another service. The current workload already shares PostgreSQL and uses a single transaction to save a result and schedule its delivery. |

## Consequences

Workers can claim another eligible job when a row lock is held. Claim order can differ from submission order, and PostgreSQL can still wait on table-level locks. Fixed leases make runtime sizing matter. An early expiry can cause duplicate computation, and an overly long lease delays recovery. PostgreSQL is required for coordination. [PostgreSQL locking documentation](https://www.postgresql.org/docs/17/sql-select.html#SQL-FOR-UPDATE-SHARE) · [Queue quickstart](../../projects/simulation_queue/README.md)
