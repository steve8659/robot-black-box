# Lost ingestion response

This report describes a controlled integration exercise with a disposable PostgreSQL schema and the FastAPI test client. The test discards the first HTTP response after the API accepts a synthetic recording.

## Impact

The API stored the recording and its samples on the first attempt. The publisher had no usable acknowledgement, so the job's delivery stayed `pending` until a retry. The test observed one additional delivery attempt, one stored recording, and matching sample data. [Test assertions](../../tests/test_postgres_queue.py)

## Timeline

| Step | Observed behavior |
| --- | --- |
| 1. Simulation completes | The job records its accepted result and adds a `pending` outbox row. |
| 2. First publisher sends the recording | FastAPI commits the run and returns `201`. The test adapter raises a retryable `DeliveryError` before the publisher receives the response. |
| 3. Publisher schedules a retry | Delivery returns to `pending`. Reading samples through the API confirms the first write already succeeded. |
| 4. The retry becomes due | The test advances the due time in PostgreSQL. A second publisher receives the same stored payload and FastAPI returns `200`. |
| 5. Delivery completes | The state is `delivered`. The API still lists one run, and the queue reports one retry. |

## Root cause

The API's database commit and the delivery worker's receipt are separate events. Losing the response leaves the publisher unable to distinguish a committed write from a failed request. A retry that assigns a new recording ID would store a second run. Dropping the retry would lose delivery if the first request never committed.

## Fix and verification

Persist the intent to send with the accepted simulation result. Retry with the same `run_id` and content, letting ingestion return the existing summary after a duplicate delivery. Mark the outbox delivered only after a publisher with a live lease receives success. A changed payload under the same ID is a conflict and stops retrying. [Design decision](../adr/0002-transactional-outbox.md)

With `TEST_DATABASE_URL` pointing to a disposable PostgreSQL instance and the test dependencies installed, run the targeted regression from the repository root.

```sh
python -m pytest -q tests/test_postgres_queue.py -k lost_ingestion
```

This test covers response loss after commit at the client boundary. A proxy-driven network interruption and a database restart exercise would cover additional failure paths.
