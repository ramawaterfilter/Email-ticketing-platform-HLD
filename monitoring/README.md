# Monitoring (Prometheus + Grafana)

Opt-in observability for the Support Desk stack. These services live behind the `monitoring`
compose profile, so they never start as part of a normal deploy (`--profile app`).

## What it collects

| Source | Exporter | What you see |
|---|---|---|
| FastAPI app | `/metrics` (prometheus-fastapi-instrumentator) | request rate, 5xx rate, latency (p50/p95), by endpoint |
| Containers | cAdvisor | per-container CPU, memory, restarts |
| Host (WSL VM) | node-exporter | CPU, memory, disk space |

Prometheus scrapes all of them over the internal Docker network and Grafana reads from Prometheus.

## Run it

```bash
docker compose --profile monitoring up -d
```

To run app + monitoring together:

```bash
docker compose --profile app --profile monitoring up -d
```

Stop just the monitoring services:

```bash
docker compose --profile monitoring down
```

## Access

- **Grafana**: http://127.0.0.1:3000 — login `admin` / `GRAFANA_ADMIN_PASSWORD` (from `.env`).
- **Prometheus**: http://127.0.0.1:9090 (use *Status → Targets* to confirm every job is `UP`).

Both bind to `127.0.0.1` only — they are **not** exposed to the LAN. Reach them from your admin
machine over Tailscale, or an SSH tunnel:

```bash
ssh -L 3000:127.0.0.1:3000 <server>
```

A dashboard named **"Support Desk — service health"** is provisioned automatically.

## Add the ready-made infra dashboards

The provisioned dashboard covers the app. For the container/host side, import these community
dashboards in Grafana (*Dashboards → New → Import*, paste the ID, pick the Prometheus datasource):

- **cAdvisor**: `14282`
- **Node Exporter Full**: `1860`

## Make it always-on (production)

The pull-based deploy only starts `--profile app`. To keep monitoring running across reboots on the
server, add `--profile monitoring` to the `docker compose up` line in `scripts/deploy.sh`. The
`restart: unless-stopped` policy then brings it back after a reboot like the rest of the stack.

## WSL notes

cAdvisor runs `privileged` with `/dev/kmsg` — the standard WSL2 workaround. node-exporter reports
the WSL VM, so "disk" is the ext4 virtual disk, not your Windows C: drive. If a target shows `DOWN`
in Prometheus, check `docker compose --profile monitoring logs <service>`.
