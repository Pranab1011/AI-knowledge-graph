-- What connectors need from the records: where each one has read up to, a log of its runs, the raw
-- files it kept, what the model cost per day (for the daily spend cap), and each role's heartbeat.

-- One sync cursor per connector and account (an account is one inbox, one API key, one workspace;
-- '' for a connector with a single source). The cursor is the connector's own JSON.
CREATE TABLE IF NOT EXISTS {schema}.connector_state (
  connector text NOT NULL CHECK (connector ~ '^[a-z][a-z0-9_]*$'),
  account text NOT NULL DEFAULT '',
  cursor jsonb,
  last_run_at timestamptz,
  last_ok_at timestamptz,
  last_error text,
  items bigint NOT NULL DEFAULT 0,
  events bigint NOT NULL DEFAULT 0,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (connector, account)
);

CREATE TABLE IF NOT EXISTS {schema}.connector_runs (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  connector text NOT NULL,
  account text NOT NULL DEFAULT '',
  trigger text NOT NULL DEFAULT 'once' CHECK (trigger IN ('once', 'schedule', 'manual')),
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  status text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'partial', 'failed', 'skipped')),
  items integer NOT NULL DEFAULT 0,
  events integer NOT NULL DEFAULT 0,
  error text
);
CREATE INDEX IF NOT EXISTS connector_runs_recent ON {schema}.connector_runs (connector, started_at DESC);

-- One row per raw file a connector kept in storage. A file already stored with the same content is
-- not written again.
CREATE TABLE IF NOT EXISTS {schema}.objects (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  connector text NOT NULL,
  path text NOT NULL UNIQUE,
  external_id text,
  content_type text,
  bytes bigint,
  sha256 text,
  occurred_at timestamptz,
  fetched_at timestamptz NOT NULL DEFAULT now(),
  attributes jsonb NOT NULL DEFAULT '{{}}' CHECK (jsonb_typeof(attributes) = 'object')
);
CREATE INDEX IF NOT EXISTS objects_source ON {schema}.objects (connector, external_id);

-- Model use per day and source (a connector's name, or 'graph' for the worker), in the engine's own
-- day (UTC). The daily spend cap reads this.
CREATE TABLE IF NOT EXISTS {schema}.model_usage (
  day date NOT NULL,
  source text NOT NULL,
  calls integer NOT NULL DEFAULT 0,
  input_tokens bigint NOT NULL DEFAULT 0,
  output_tokens bigint NOT NULL DEFAULT 0,
  usd numeric(12, 6) NOT NULL DEFAULT 0,
  PRIMARY KEY (day, source)
);

-- Each running role's last sign of life, for doctor and health checks.
CREATE TABLE IF NOT EXISTS {schema}.heartbeats (
  role text NOT NULL,
  instance text NOT NULL,
  beat_at timestamptz NOT NULL DEFAULT now(),
  detail jsonb NOT NULL DEFAULT '{{}}',
  PRIMARY KEY (role, instance)
);
