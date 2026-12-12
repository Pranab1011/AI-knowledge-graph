# AI Knowledge Graph

A memory layer for AI tools. It keeps what happened, why, who was involved and where to look, as a
temporal knowledge graph ([Graphiti](https://github.com/getzep/graphiti) on Neo4j) with every source
event kept in Postgres, and serves it to any MCP client (Claude Code, Cursor, Codex, ...) as a remote
MCP server with `recall`, `remember` and `correct`. Optional connectors feed it from other sources on a
schedule.

> Status: early. The core, the roles and the connector framework are here; real connectors (email,
> meetings, social) come next.

## How it works

```
AI tools ──MCP──▶ serve ──remember──▶ Postgres (episodes: the queue and the record)
                    │                       │
                    └──recall──▶ Neo4j ◀── worker (one event at a time, oldest first, via Graphiti)
connectors ──▶ jobs ──fetch / to_events──▶ Postgres        raw files ──▶ storage (folder or S3)
```

- **Facts have dates.** Each fact records when it became true and, once contradicted, when it stopped.
  `recall` runs two searches, what is true now and all of history, and shows each fact with its source
  event, author and dates. Nothing is deleted; `correct` retires or restores a fact with a note.
- **Facts age by kind.** Durable ones (lessons, preferences, decisions) never rank down for age;
  volatile ones (status, next steps, owners) are flagged "check live" once older than 14 days.
- **Profiles decide what memory may contain**: entity and relation types, the model's extraction
  instructions, ageing rules, whether money amounts are masked, and optional scorecard measures. A
  neutral `default` and a fuller `examples/agency` are built in; yours can live in a YAML file or in
  your own Python package (`CONTEXT_PROFILE=my_package.profiles:PROFILE`).
- **Secrets never reach the model or memory**: every event and every model prompt from a connector is
  redacted in code first.

## Quick start (local)

Python 3.10+, a Postgres 13+ and a Neo4j 5.

```bash
pip install -e ".[s3]"
cp .env.example .env            # fill in DATABASE_URL, NEO4J_*, ANTHROPIC_API_KEY, VOYAGE_API_KEY
ai-knowledge-graph doctor       # what is set, missing and reachable
ai-knowledge-graph migrate      # creates the schema (default: context)
ai-knowledge-graph admin add-person ada "Ada Lovelace"   # prints Ada's token once
ai-knowledge-graph serve --with-worker                   # http://localhost:8080/mcp
```

Connect a client with the token, for example Claude Code's `.mcp.json`:

```json
{"mcpServers": {"memory": {"type": "http", "url": "http://localhost:8080/mcp",
  "headers": {"Authorization": "Bearer ${CONTEXT_TOKEN}"}}}}
```

## Roles

One package and one Docker image; the command picks the role.

| Command | Role | Health |
| --- | --- | --- |
| `ai-knowledge-graph serve [--with-worker]` | MCP server at `/mcp`; every request but `/health` needs a personal token | `GET /health`, and the heartbeat file |
| `ai-knowledge-graph worker` | Moves saved events into the graph, one at a time, oldest first; retries a failed event 3 times, then leaves it `failed` | heartbeat file |
| `ai-knowledge-graph jobs` | Built-in scheduler: each enabled connector on its own cron (UTC) | heartbeat file |
| `ai-knowledge-graph jobs --once [--only a,b]` | One pass of every enabled connector, for Railway cron or any outside scheduler; exits non-zero only if all failed | exit code |
| `ai-knowledge-graph migrate [--grant-to ROLE]` | Creates or updates the schema | exit code |
| `ai-knowledge-graph doctor [--offline] [--json]` | Settings, connectivity, connectors, roles | exit code |
| `ai-knowledge-graph health [ROLE...]` | The container health check: every role started here beat in the last 2 minutes | exit code |

Run them together (`serve --with-worker` plus `jobs`) or as separate services, in containers or not.

```bash
docker build -t ai-knowledge-graph .
docker run --env-file .env ai-knowledge-graph migrate
docker run --env-file .env -p 8080:8080 ai-knowledge-graph serve
docker run --env-file .env -v engine-data:/data ai-knowledge-graph worker
docker run --env-file .env -v engine-data:/data ai-knowledge-graph jobs
```

## Databases

- **Postgres**: any Postgres 13+ (plain, Supabase, Neon, RDS) through `DATABASE_URL`. Everything lives
  in one schema (`CONTEXT_DB_SCHEMA`, default `context`), and `migrate` needs rights on that schema only:
  if a DBA creates it (`CREATE SCHEMA context AUTHORIZATION engine`), the engine's login needs no other
  privilege. Row-level security is turned on for every table, and on Supabase the public API roles are
  kept out. `--grant-to ROLE` lets a separate, existing login read and write (never delete). Use a direct
  or session-mode connection: connector runs hold an advisory lock.
- **Neo4j 5**: a container or AuraDB (`neo4j+s://<id>.databases.neo4j.io`; the database name is taken from
  the instance id).

## Storage

Connectors keep raw files (a transcript, a thread as fetched) in `STORAGE_BACKEND=local` (a folder;
mount a volume at `/data` in the container), `s3` (AWS S3, MinIO, Cloudflare R2, Supabase Storage's S3
endpoint: `S3_BUCKET`, `S3_ENDPOINT_URL`, keys) or `none`.

## Settings

From the environment, then `.env` (never overriding what is set). With a Doppler service token in the
real environment (`DOPPLER_TOKEN`, or the variable `CONTEXT_DOPPLER_TOKEN_VAR` names), its secrets are
fetched once at start and laid over the environment; if Doppler is down, what is set stands. Every
setting is listed in [`.env.example`](.env.example).

Graphiti's anonymous telemetry is off unless you set `GRAPHITI_TELEMETRY_ENABLED=true`.

## Connectors

Every connector is optional and off until enabled in `connectors.yaml` (see
[`connectors.example.yaml`](connectors.example.yaml)) or by `CONNECTORS=a,b`. A disabled connector is
never imported and its settings are never required. Built in so far: `dummy`, which makes numbered notes
to show the plumbing working:

```bash
CONNECTORS=dummy ai-knowledge-graph doctor
CONNECTORS=dummy ai-knowledge-graph jobs --once
```

Spending is capped per UTC day: `CONTEXT_DAILY_USD` for all connectors' own model calls,
`daily_usd` per connector in `connectors.yaml`, and optionally `CONTEXT_WORKER_DAILY_USD` for graph
extraction. Writing a connector, including one in a separate package: [docs/connectors.md](docs/connectors.md).

## Tests

```bash
pytest                                                                  # offline
CONTEXT_TEST_ADMIN_URL=postgresql://postgres:postgres@127.0.0.1:5432/postgres pytest   # also a real Postgres
```

The second form creates and drops its own database and roles on that server. Never point it at production.

## Licence

Apache 2.0. See [LICENSE](LICENSE).
