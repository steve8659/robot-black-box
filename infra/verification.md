# Deployment verification

## Measured loopback run

The deployment smoke script ran against a fresh PostgreSQL database, a real FastAPI process, two independent simulation worker processes, and one incident-summary worker. The simulation worker ran MuJoCo and delivered the recording through the ingestion API. The exact script was invoked on the repository root with `python - < scripts/verify_queued_replay.py`.

| Check | Observed result |
| --- | --- |
| Run ID | `smoke-5d4b87fbaea34570bfa56d3be99b50b6` |
| Queue state and delivery | `completed`, `delivered` |
| Ingestion response | HTTP `201` |
| Recording size | 585 readings |
| IMU dropout | 15 missing readings, sequences 40–54 inclusive |
| Cited boundary sequences | 39 and 55 |
| Summary source | `rule` |
| API readiness and metrics | Health returned `ok`. The HTTP request metric was present. |

The summary worker logged acceptance on its first attempt. This was a loopback process run without Docker containers. The output above was captured from the original tool result before a workspace reset removed the scratch logs.

## Deployment harness

A separate local Terraform test used simulated SSH, Docker and HTTP commands. It passed private and public activation paths, preserved the generated database credential across activations, rejected a corrupted archive, rejected a mismatched worker count, and checked that Docker would receive the exact queued-replay script on standard input.

The VPS activation script requires the requested worker count and a passing queued replay before marking the release current. No OVH VPS was reached in these checks. A live verification requires authorized access to the existing Ubuntu VPS and a successful activation there. The public HTTPS check also requires a configured domain.
