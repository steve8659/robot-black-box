# ADR 0002 · Save the simulation result with a delivery outbox

**Status** Accepted

## Context

A completed simulation writes its recording to the job database, then sends it over HTTP to the ingestion API. The worker can stop between these operations. The ingestion API can commit the recording while its response fails to reach the publisher.

## Decision

The fenced completion statement writes the accepted recording and one outbox row for its job ID in a single PostgreSQL transaction. A publisher claims that row with its own lease and sends the saved recording outside the database transaction. On success it records delivery. With the summary worker enabled, that same acknowledgement transaction also enqueues the incident summary. [Queue implementation](../../projects/simulation_queue/postgres_queue.py)

The ingestion API keys recordings by `run_id` and compares the content digest on replay. The first committed write returns `201`. An equivalent retry returns `200` with the existing recording summary. Reusing the ID for changed content returns `409`, which the publisher treats as terminal. Retryable failures back off. An expired publisher cannot acknowledge delivery for a newer lease. [Ingestion storage](../../robot_black_box/storage.py) · [HTTP ingestion API](../../robot_black_box/api.py)

## Alternatives

| Option | Tradeoff |
| --- | --- |
| Commit the result, then post directly from the simulation worker | A crash between the commit and POST leaves a result with no scheduled delivery. |
| Post to ingestion before committing the accepted result | A successful POST can make telemetry visible before the queue has accepted its result. It can leave the two states out of sync if the local commit fails. |
| Hold the database transaction during the POST | Keeps locks open during network I/O. A successful remote commit and a failed local transaction are still possible. |

## Consequences

The queue can recover a pending send and retry it safely. The HTTP request may run more than once, while equivalent deliveries create one stored recording. The delivery can end in `dead` on a terminal response, exhausted retries, or expiry of the final lease. Operators can inspect this state and need a retention policy for long-running deployments. [Lost-response exercise](../postmortems/lost-response.md) · [Integration tests](../../tests/test_postgres_queue.py)
