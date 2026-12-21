# Deploy Robot Black Box to an existing VPS

Terraform ships a committed revision to an existing Ubuntu VM over SSH and starts the API, PostgreSQL, simulation workers, and Prometheus with Docker Compose. This works with an already-provisioned OVHcloud VPS. The Terraform configuration manages the deployment operation and does not order or terminate a server.

```mermaid
flowchart LR
  Admin[Administrator] -->|SSH tunnel| API[Telemetry API]
  Admin -->|SSH tunnel| Metrics[Prometheus]
  Public[Optional public browser] -->|HTTPS read only| Gateway[Caddy]
  Gateway --> API
  Workers[Simulation workers] --> API
  API --> DB[(PostgreSQL)]
  Workers --> DB
  Metrics --> API
  Metrics --> Exporter[Queue metrics]
  Exporter --> DB
```

## Before applying

- Use an existing Ubuntu VM with Docker Engine, Docker Compose 2.24.4 or newer, OpenSSH, `curl`, `openssl`, and `flock`. The SSH user needs Docker access. On a new VM, install Docker from the official Ubuntu instructions. [Docker installation](https://docs.docker.com/engine/install/ubuntu/)
- Run Terraform 1.4 or newer from a trusted machine with Bash, Git, OpenSSH, and OpenSSL. On Windows, the controller can be WSL. Configure your SSH key or agent and verify the server host key against a trusted source before connecting. The deploy script requires strict host-key checking and noninteractive SSH.
- Allow SSH only from your administration addresses when possible. Keep the published loopback services on ports 8000 and 9090 private, and keep PostgreSQL and worker ports off the public interface. Only the optional HTTPS mode needs public TCP 80 and 443.

## Apply from the repository root

Set the hostname or address and the SSH user for your existing VM. The checkout must contain the Git commit being deployed. The command ships a checksum-verified archive of the committed files, so workstation secrets, generated data, and other uncommitted files stay local.

```bash
export TF_VAR_vm_host='your-vps-hostname'
export TF_VAR_ssh_user='ubuntu'
export TF_VAR_git_revision="$(git rev-parse HEAD)"
terraform -chdir=infra init -backend=false && terraform -chdir=infra apply
```

Set `TF_VAR_ssh_port` for a nonstandard SSH port and `TF_VAR_worker_count` to adjust the worker pool. Start with the default two workers and review memory and CPU before scaling on a small VPS. The API, database, and workers share that VM by default. To run workers on independent machines, use the worker image on those hosts with a private route to the same PostgreSQL database and ingestion API.

By default the explorer and metrics are reachable through the `ssh_tunnel` command shown by `terraform -chdir=infra output`. Open `http://127.0.0.1:8000` for the explorer and `http://127.0.0.1:9090` for Prometheus after connecting.

For an optional public demo, use a dedicated DNS name pointed at the VPS and set `TF_VAR_public_domain`. Open 80 and 443 before applying. Caddy obtains and renews the certificate. The public gateway allows only the explorer files and telemetry replay reads, so publish only recordings you intend to share. Prometheus, queue metrics and writes stay private. [Caddy automatic HTTPS](https://caddyserver.com/docs/automatic-https)

## Verify and operate

Terraform waits for Compose, verifies the API database check and Prometheus readiness, and checks the requested worker count. Before marking the revision current, it submits a fresh synthetic run and verifies queue completion, delivery, a count of 585 recorded readings, and the cited 15-reading IMU gap. The deployment log prints the run ID and smoke results. Public mode also checks HTTPS replay, writes returning `405`, and private metrics returning `404`.

On the VPS, run the following from an SSH session to inspect the deployed stack and submit a test job.

```bash
cd "$HOME/.local/state/robot-black-box/current"
compose=(docker compose --project-name robot-black-box-cloud \
  --env-file "$HOME/.local/state/robot-black-box/environment" \
  -f compose.yml -f compose.platform.yml -f infra/compose.cloud.yml)
"${compose[@]}" ps
"${compose[@]}" logs --tail 50 worker
job_id="cloud-smoke-$(date +%s)"
"${compose[@]}" exec -T worker python -m projects.simulation_queue.postgres_queue submit "$job_id" --drop-imu
"${compose[@]}" exec -T worker python -m projects.simulation_queue.postgres_queue status "$job_id"
```

Recheck status until telemetry is accepted, then find the same run ID in the explorer. For public mode, add `--profile public` to Compose commands that inspect the gateway.

The host-generated database password is preserved in a mode-0600 file outside the checkout and Terraform state. Back up that file and the database separately using your VPS backup policy. This example writes a SQL dump outside the checkout.

```bash
umask 077
"${compose[@]}" exec -T db pg_dump -U black_box -d robot_black_box > "${HOME}/robot-black-box-$(date +%F).sql"
```

## Design decisions and tradeoffs

- The Terraform state tracks the target and committed revision. Docker volumes retain data across deployments. Set `TF_VAR_git_revision` to a previously tested commit and apply to roll back the application. Check database compatibility before changing versions and keep a backup before future schema changes.
- Private loopback listeners let administrators test ingestion and inspect metrics through SSH. The HTTPS gateway adds a read-only demo on its own DNS name and persists certificate state across releases.
- PostgreSQL coordinates leases for all workers. A single VM keeps the demo easy to operate, while a VM or disk outage still affects the whole stack. Production deployments would need independently managed database backups and a failure-domain plan.
- A Terraform destroy removes only the deployment record from Terraform state. To stop the stack while retaining its data, use `"${compose[@]}" --profile public down` on the VPS.

## Validate without a server

```bash
terraform -chdir=infra fmt -check
terraform -chdir=infra init -backend=false
terraform -chdir=infra validate
terraform -chdir=infra plan \
  -var 'vm_host=192.0.2.10' \
  -var 'ssh_user=ubuntu' \
  -var 'git_revision=0123456789abcdef0123456789abcdef01234567'
```

The example plan records a deployment to the reserved documentation IP for inspection. Only apply with the address and authorized SSH credentials for your own VPS.
