<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/mark-dark.svg">
    <img src="docs/images/mark-light.svg" alt="" width="36" align="top">
  </picture>
  AI Knowledge Graph
</h1>

[![CI](https://github.com/Pranab1011/AI-knowledge-graph/actions/workflows/ci.yml/badge.svg)](https://github.com/Pranab1011/AI-knowledge-graph/actions/workflows/ci.yml)
![Python 3.10+](https://img.shields.io/badge/Python-3.10+-3776AB?logo=python&logoColor=white)
![Neo4j 5](https://img.shields.io/badge/Neo4j-5-4581C3?logo=neo4j&logoColor=white)
![PostgreSQL 13+](https://img.shields.io/badge/PostgreSQL-13+-4169E1?logo=postgresql&logoColor=white)
![MCP server](https://img.shields.io/badge/MCP-server-1f2328?logo=modelcontextprotocol&logoColor=white)
[![Apache 2.0](https://img.shields.io/badge/licence-Apache_2.0-1a7f64)](LICENSE)

A shared memory for your AI tools. Tell Claude Code something today, and Cursor or a teammate's
assistant can recall it next month, with who said it, when, and whether it is still true.

It runs on your own machine or server and works with any tool that speaks
[MCP](https://modelcontextprotocol.io).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/architecture-dark.svg">
  <img src="docs/images/architecture-light.svg" alt="AI tools talk over MCP to the serve role. Notes are saved in Postgres, the worker turns them into facts in Neo4j using Claude and Voyage AI, and recall reads them back. Optional connectors feed Postgres through the jobs role.">
</picture>

> **Status: early.** The memory server and the connector framework are here. Connectors for email,
> meetings and social accounts are not built yet. See [what's next](#whats-next).

## Install

You need [Docker](https://docs.docker.com/get-docker/), an
[Anthropic API key](https://platform.claude.com/settings/keys) and a
[Voyage AI API key](https://docs.voyageai.com/docs/api-key-and-installation). Docker starts Postgres and Neo4j for you.

**1. Get the code and create your settings file.**

```bash
git clone https://github.com/Pranab1011/AI-knowledge-graph.git
cd AI-knowledge-graph
cp .env.example .env
```

**2. Open `.env` and fill in `ANTHROPIC_API_KEY` and `VOYAGE_API_KEY`.** The rest can stay as it is.

**3. Start it.** The first start takes a few minutes to download and build.

```bash
docker compose up -d
```

**4. Create your token.** It is shown once, so copy it.

```bash
docker compose exec serve ai-knowledge-graph admin add-person ada "Ada Lovelace"
```

The server is now at `http://localhost:8080/mcp`. If something looks wrong, ask it what is missing:

```bash
docker compose exec serve ai-knowledge-graph doctor
```

## Connect your AI tool

Replace `YOUR_TOKEN` with the token from step 4.

**Claude Code**

```bash
claude mcp add --scope user --transport http memory http://localhost:8080/mcp \
  --header "Authorization: Bearer YOUR_TOKEN"
```

**Cursor**, in `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "memory": {
      "url": "http://localhost:8080/mcp",
      "headers": { "Authorization": "Bearer YOUR_TOKEN" }
    }
  }
}
```

**Codex**, in `~/.codex/config.toml`, with the token in the `MEMORY_TOKEN` environment variable:

```toml
[mcp_servers.memory]
url = "http://localhost:8080/mcp"
bearer_token_env_var = "MEMORY_TOKEN"
```

Then try it. Say "Remember that Harbor Books prefers email to phone calls", wait a minute or two, and ask
"How does Harbor Books like to be contacted?" in a new chat.

## How it works

The numbers match the picture above.

1. **An assistant saves a note** with `remember`. Keys and passwords are masked, and the note is stored
   in Postgres under the name of the person whose token was used.
2. **The worker turns notes into facts**, one at a time and in date order. Claude reads the note and
   picks out people, organizations, decisions and how they relate. Voyage AI makes the facts searchable
   by meaning. [Graphiti](https://github.com/getzep/graphiti) writes them to Neo4j and works out which
   older facts they contradict.
3. **An assistant asks** with `recall`, and gets what is true now, what used to be true, and where each
   fact came from.
4. **Connectors save notes too**, without anyone asking, by reading other sources on a schedule.

### Facts have dates

When something changes, the old fact is not overwritten. It gets an end date, so you can still ask what
was true before.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/fact-dark.svg">
  <img src="docs/images/fact-light.svg" alt="Ada says in January that Harbor Books prefers phone calls. Grace says in March that they asked for email. Memory keeps both: phone calls until 3 March, and email from then on.">
</picture>

This is what `recall` returns for that example, with the long lines wrapped:

```
## True now
- [8c21] Harbor Books prefers email
  (PREFERS; true from 2026-03-03, recorded 2026-03-03)
  · source: note by grace on 2026-03-03 [event 41]

## Older or retired
- [5f07] Harbor Books prefers phone calls
  (PREFERS; true from 2026-01-12, until 2026-03-03, recorded 2026-01-12)
  · source: note by ada on 2026-01-12 [event 12]
```

If a fact is wrong, `correct` retires it with a note saying why. Nothing is deleted. Facts that go out of
date quickly, such as a status or a next step, are marked "check live data" after 14 days.

### What it remembers is up to you

A profile lists the kinds of things and relationships to look for, and the instructions Claude follows.
The [default](ai_knowledge_graph/profiles/default.yaml) covers people, organizations, projects, decisions
and topics. The [agency example](ai_knowledge_graph/profiles/examples/agency.yaml) is for a business with
clients, and `CONTEXT_PROFILE=examples/agency` turns it on.

To write your own, copy one to `ai_knowledge_graph/profiles/mine.yaml`, set `CONTEXT_PROFILE=mine`, and
rebuild with `docker compose up -d --build`.

## Everyday commands

With Docker, put `docker compose exec serve` in front of each `ai-knowledge-graph` command.

| To | Run |
| --- | --- |
| Give a teammate a token | `ai-knowledge-graph admin add-person grace "Grace Hopper"` |
| Keep a client or project separate | `ai-knowledge-graph admin add-group harbor-books "Harbor Books"` |
| See the queue and what it has cost | `ai-knowledge-graph admin status` |
| Retry notes that failed | `ai-knowledge-graph admin retry-failed` |
| Check settings and connections | `ai-knowledge-graph doctor` |
| Browse the graph | open <http://localhost:7474>, user `neo4j`, password from `.env` |
| Update to the latest version | `git pull && docker compose up -d --build` |
| Stop, keeping the data | `docker compose down` |

Docker Compose accepts connections from your own machine only. To share the server with a team, put it
behind a reverse proxy with HTTPS.

## Connectors

Connectors are off until you turn them on. The only one so far is `dummy`, which writes a few numbered
notes to show that everything is connected. To try it, set `CONNECTORS=dummy` in `.env` and run:

```bash
docker compose --profile connectors up -d
```

To read from a source of your own, see [Writing a connector](docs/connectors.md).

## Run it without Docker

You need Python 3.10 or later, Postgres 13 or later and Neo4j 5. Fill in the database addresses in `.env`
as well as the two keys.

```bash
pip install .
ai-knowledge-graph migrate
ai-knowledge-graph admin add-person ada "Ada Lovelace"
ai-knowledge-graph serve --with-worker
```

For a hosted Postgres or Neo4j, separate services, file storage and spending limits, see
[Configuration](docs/configuration.md).

## What's next

- **Email and meeting connectors.** Gmail and Google Meet first, so decisions made there are remembered
  without anyone saving them by hand.
- **A work log.** Coding assistants will record what they finished and what is left, so the next session, or
  a teammate, can pick up from there.
- **Live data.** Read-only access to your own databases, so an assistant can check today's figures alongside
  what it remembers.

## Development

```bash
pip install -e ".[dev]"
ruff check .
pytest
```

The tests need no keys or databases. Set `CONTEXT_TEST_ADMIN_URL` to a Postgres server to run the database
tests too. They create and drop their own databases and roles, so never use a production server.

## Licence

[Apache 2.0](LICENSE). Product names and logos belong to their owners, and using them here does not imply
endorsement.
