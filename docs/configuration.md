# Configuration

Settings come from environment variables and an `.env` file. [`.env.example`](../.env.example) lists every
one with its default. Run `ai-knowledge-graph doctor` after a change to see what is missing or unreachable.

## Roles

One package and one Docker image. The command picks the role, so you can run them together or as separate
services.

| Command | What it does | Health check |
| --- | --- | --- |
| `serve` | The MCP server at `/mcp`. Every request needs a personal token, except `/health` | `GET /health` |
| `serve --with-worker` | The same, with the worker in one process | `GET /health` |
| `worker` | Turns saved events into facts. A failed event is tried 3 times, then left as `failed` | `ai-knowledge-graph health` |
| `jobs` | Runs each enabled connector on its own schedule (UTC) | `ai-knowledge-graph health` |
| `jobs --once [--only a,b]` | Runs connectors once and exits, for an outside scheduler. Fails only if all of them failed | exit code |
| `migrate [--grant-to ROLE]` | Creates or updates the database schema. Safe to repeat | exit code |

As separate containers:

```bash
docker build -t ai-knowledge-graph .
docker run --env-file .env ai-knowledge-graph migrate
docker run --env-file .env -p 8080:8080 ai-knowledge-graph serve
docker run --env-file .env -v files:/data ai-knowledge-graph worker
docker run --env-file .env -v files:/data ai-knowledge-graph jobs
```

## Postgres

Any Postgres 13 or later works, including Supabase, Neon and RDS. Set `DATABASE_URL`.

- Everything lives in one schema, `context` unless you set `CONTEXT_DB_SCHEMA`. The login needs rights on
  that schema only, so a DBA can create it first: `CREATE SCHEMA context AUTHORIZATION engine`.
- Use a direct or session-mode connection. Connector runs hold a lock that a transaction-mode pooler
  would lose.
- Row-level security is on for every table, and on Supabase the public API roles are kept out.
- `migrate --grant-to ROLE` lets another existing login read and write, but never delete.

## Neo4j

Use Neo4j 5 in a container or on AuraDB. For AuraDB, set `NEO4J_URI` to
`neo4j+s://<id>.databases.neo4j.io`; the database name is taken from the address.

## Models

Claude Haiku 5.5 reads the notes and Voyage AI's `voyage-4` makes the embeddings. Change them with
`CONTEXT_MODEL`, `CONTEXT_EFFORT` and `CONTEXT_EMBEDDING_MODEL`. Every embedding in a graph must come from
the same model at the same size, so choose the embedding model before you load data.

## Spending limits

Limits are in USD per UTC day.

| Setting | Limits |
| --- | --- |
| `CONTEXT_WORKER_DAILY_USD` | Turning events into facts. No limit unless you set it |
| `CONTEXT_DAILY_USD` | Model calls by all connectors together. 5 by default |
| `daily_usd` in `connectors.yaml` | Model calls by one connector |

Costs are worked out from `CONTEXT_PRICE_INPUT` and `CONTEXT_PRICE_OUTPUT`, in USD per million tokens. If you
change the model, change these too. Embeddings are not counted.

## File storage

Connectors can keep the raw files they fetch. Choose where with `STORAGE_BACKEND`:

- `local`: a folder, `STORAGE_PATH`. In a container, mount a volume at `/data`.
- `s3`: AWS S3, MinIO, Cloudflare R2 or Supabase Storage. Set `S3_BUCKET` and the keys, and
  `S3_ENDPOINT_URL` for anything but AWS.
- `none`: raw files are not kept.

## Connectors

Copy [`connectors.example.yaml`](../connectors.example.yaml) to `connectors.yaml` to turn connectors on and
set their schedules. `CONNECTORS=a,b` in the environment overrides which ones are on. Secrets never go in the
file. Docker Compose does not mount `connectors.yaml`, so use `CONNECTORS` there, or add the mount yourself.

## Doppler

If `DOPPLER_TOKEN` is set in the real environment, not in `.env`, the secrets in that Doppler config are
read once at start and replace any variables with the same names. If Doppler cannot be reached, the
variables already set are used. `CONTEXT_DOPPLER_TOKEN_VAR` names a different token variable.

## Telemetry

Graphiti's anonymous usage reports are off. Set `GRAPHITI_TELEMETRY_ENABLED=true` to turn them on.
