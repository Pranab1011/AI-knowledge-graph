-- The engine's own records. Everything lives in one schema ({schema}), so the engine needs rights on
-- that schema only. They hold who and where, and every event saved to memory; the graph can be rebuilt
-- from them. Nothing here is deleted by the engine: corrections are added.

-- Memory partitions (Graphiti group_id): a client, a project, a team. `pointers` says where the live
-- data about it is kept (ids in other systems, links); the engine never guesses these from names.
-- The default group (CONTEXT_DEFAULT_GROUP) needs no row.
CREATE TABLE IF NOT EXISTS {schema}.groups (
  key text PRIMARY KEY CHECK (key ~ '^[a-z0-9][a-z0-9_-]*$'),
  name text NOT NULL,
  aliases text[] NOT NULL DEFAULT '{{}}',
  pointers jsonb NOT NULL DEFAULT '{{}}' CHECK (jsonb_typeof(pointers) = 'object'),
  active boolean NOT NULL DEFAULT true,
  updated_by text NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- One row per person who can read or write memory. Only a hash of their token is kept.
CREATE TABLE IF NOT EXISTS {schema}.people (
  id text PRIMARY KEY CHECK (id ~ '^[a-z0-9][a-z0-9_-]*$'),
  name text NOT NULL,
  token_hash text NOT NULL UNIQUE,
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- Every event saved to memory, kept here first. It is the queue the graph worker reads (oldest
-- reference_time first), the record of who said what, and the source the graph can be rebuilt from.
CREATE TABLE IF NOT EXISTS {schema}.episodes (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  group_id text NOT NULL CHECK (group_id ~ '^[a-z0-9][a-z0-9_-]*$'),
  kind text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]*$'),
  trust text NOT NULL CHECK (trust IN ('exact', 'high', 'medium', 'low')),
  author text NOT NULL,
  name text NOT NULL,
  body text NOT NULL,
  source_description text NOT NULL,
  source text,                        -- the connector that saved it, if any
  reference_time timestamptz NOT NULL,
  dedupe_key text UNIQUE,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'processing', 'done', 'failed')),
  attempts integer NOT NULL DEFAULT 0,
  error text,
  graph_uuid text,
  input_tokens integer,
  output_tokens integer,
  created_at timestamptz NOT NULL DEFAULT now(),
  claimed_at timestamptz,
  processed_at timestamptz
);
CREATE INDEX IF NOT EXISTS episodes_queue ON {schema}.episodes (status, reference_time, id) WHERE status IN ('pending', 'processing');
CREATE INDEX IF NOT EXISTS episodes_group ON {schema}.episodes (group_id, reference_time DESC);
CREATE INDEX IF NOT EXISTS episodes_graph ON {schema}.episodes (graph_uuid);
CREATE INDEX IF NOT EXISTS episodes_processed ON {schema}.episodes (processed_at) WHERE status = 'done';

-- Who retired, restored or replaced which fact, and why.
CREATE TABLE IF NOT EXISTS {schema}.corrections (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person text NOT NULL,
  fact_uuid text,
  action text NOT NULL CHECK (action IN ('retire', 'restore', 'replace')),
  note text NOT NULL,
  new_fact text,
  episode_id bigint REFERENCES {schema}.episodes(id),
  created_at timestamptz NOT NULL DEFAULT now()
);
