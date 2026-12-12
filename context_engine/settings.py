"""Settings, read from the environment.

Order, highest first:

1. Real environment variables (a container's, Railway's, your shell's).
2. Doppler, only when a Doppler service token is a real environment variable (``DOPPLER_TOKEN`` by
   default, or the variable named by ``CONTEXT_DOPPLER_TOKEN_VAR``). Its secrets are fetched once at
   start and laid over the environment. A token in ``.env`` starts no fetch, so local runs stay local.
3. A ``.env`` file: ``CONTEXT_ENV_FILE`` if set, else ``.env`` in the working directory. It never
   overrides a variable that is already set.

Nothing here connects to anything; ``doctor`` does the checking.
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("context_engine.settings")

os.environ.setdefault("GRAPHITI_TELEMETRY_ENABLED", "false")

DOPPLER_URL = "https://api.doppler.com/v3/configs/config/secrets/download"
_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def read_env_file(path):
    """{name: value} from a .env-style file; blank lines and comments ignored, quotes stripped."""
    values = {}
    path = Path(path)
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_env_file(path=None, environ=None):
    """Adds a .env file's values to the environment without overriding what is set. Returns the names added."""
    environ = os.environ if environ is None else environ
    path = path or environ.get("CONTEXT_ENV_FILE") or Path.cwd() / ".env"
    added = []
    for key, value in read_env_file(path).items():
        if key not in environ:
            environ[key] = value
            added.append(key)
    return added


def load_doppler(environ=None, get=None, attempts=3, sleep=time.sleep):
    """Reads every secret in one Doppler config (named by its service token) and lays them over the
    environment. Returns the names set. If Doppler cannot be reached, the variables already set stand
    and a warning says so: a start must not depend on Doppler being up."""
    environ = os.environ if environ is None else environ
    token_var = environ.get("CONTEXT_DOPPLER_TOKEN_VAR", "DOPPLER_TOKEN")
    token = environ.get(token_var)
    if not token:
        return []
    if get is None:
        import httpx

        get = httpx.get
    secrets = None
    for attempt in range(1, attempts + 1):
        try:
            response = get(DOPPLER_URL, params={"format": "json"},
                           headers={"Authorization": f"Bearer {token}"}, timeout=10)
            response.raise_for_status()
            secrets = response.json()
            break
        except Exception as failed:  # the reason only: the request, and so the token, is never logged
            if attempt == attempts:
                log.warning("Doppler could not be read (%s); using the variables already set", type(failed).__name__)
                return []
            sleep(2 * attempt)
    names = [name for name in secrets if not name.startswith("DOPPLER_")]  # Doppler's own labels
    for name in names:
        environ[name] = str(secrets[name])
    return names


_loaded = False
FROM_DOPPLER: list[str] = []


def bootstrap(environ=None):
    """Loads Doppler (if configured) and then .env, once per process. Every entry point calls this."""
    global _loaded, FROM_DOPPLER
    if _loaded and environ is None:
        return
    FROM_DOPPLER = load_doppler(environ)
    load_env_file(environ=environ)
    _loaded = environ is None or _loaded


def _list(value):
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def _bool(value, default=False):
    if value is None or value == "":
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    # Records: any Postgres 13+ (plain, Supabase, Neon, RDS ...). The engine writes only to its own schema.
    database_url: str | None = None
    db_schema: str = "context"
    # Graph: any Neo4j 5 (a container or AuraDB).
    neo4j_uri: str | None = None
    neo4j_user: str = "neo4j"
    neo4j_password: str | None = None
    neo4j_database: str | None = None
    # Models: Anthropic for every model call, Voyage AI for embeddings.
    anthropic_api_key: str | None = None
    voyage_api_key: str | None = None
    model: str = "claude-haiku-5-5"
    effort: str = "high"
    embedding_model: str = "voyage-4"
    embedding_dimensions: int = 1024
    price_per_m_input: float = 0.10
    price_per_m_output: float = 0.50
    # What memory may contain, and how facts age.
    profile: str = "default"
    default_group: str = "main"
    stale_after_days: int = 14
    team: list[str] = field(default_factory=list)
    timezone: str = "UTC"
    # Raw files fetched by connectors.
    storage_backend: str = "local"            # local | s3 | none
    storage_path: str = "./data/objects"
    s3_bucket: str | None = None
    s3_endpoint_url: str | None = None
    s3_region: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    s3_prefix: str = ""
    # Connectors and spending.
    connectors: list[str] | None = None       # CONNECTORS=a,b overrides connectors.yaml when set
    connectors_file: str = "connectors.yaml"
    daily_usd: float = 5.0                    # model spend per day by connectors, all together
    worker_daily_usd: float | None = None     # graph extraction per day; unset means no cap
    # Service.
    port: int = 8080
    public_url: str | None = None
    serve_with_worker: bool = False
    health_dir: str = "/tmp/context-engine"
    environ: dict = field(default_factory=dict, repr=False)

    @classmethod
    def from_env(cls, environ=None):
        e = dict(os.environ if environ is None else environ)
        get = e.get
        connectors = get("CONNECTORS")
        worker_cap = get("CONTEXT_WORKER_DAILY_USD")
        settings = cls(
            database_url=get("CONTEXT_DATABASE_URL") or get("DATABASE_URL"),
            db_schema=get("CONTEXT_DB_SCHEMA", "context"),
            neo4j_uri=get("NEO4J_URI"),
            neo4j_user=get("NEO4J_USER") or get("NEO4J_USERNAME") or "neo4j",
            neo4j_password=get("NEO4J_PASSWORD"),
            neo4j_database=get("NEO4J_DATABASE"),
            anthropic_api_key=get("ANTHROPIC_API_KEY"),
            voyage_api_key=get("VOYAGE_API_KEY"),
            model=get("CONTEXT_MODEL", "claude-haiku-5-5"),
            effort=get("CONTEXT_EFFORT", "high"),
            embedding_model=get("CONTEXT_EMBEDDING_MODEL", "voyage-4"),
            embedding_dimensions=int(get("CONTEXT_EMBEDDING_DIMENSIONS", "1024")),
            price_per_m_input=float(get("CONTEXT_PRICE_INPUT", "0.10")),
            price_per_m_output=float(get("CONTEXT_PRICE_OUTPUT", "0.50")),
            profile=get("CONTEXT_PROFILE", "default"),
            default_group=get("CONTEXT_DEFAULT_GROUP", "main"),
            stale_after_days=int(get("CONTEXT_STALE_AFTER_DAYS", "14")),
            team=_list(get("CONTEXT_TEAM")),
            timezone=get("CONTEXT_TIMEZONE", "UTC"),
            storage_backend=get("STORAGE_BACKEND", "local").lower(),
            storage_path=get("STORAGE_PATH", "./data/objects"),
            s3_bucket=get("S3_BUCKET"),
            s3_endpoint_url=get("S3_ENDPOINT_URL"),
            s3_region=get("S3_REGION"),
            s3_access_key_id=get("S3_ACCESS_KEY_ID"),
            s3_secret_access_key=get("S3_SECRET_ACCESS_KEY"),
            s3_prefix=get("S3_PREFIX", ""),
            connectors=_list(connectors) if connectors is not None else None,
            connectors_file=get("CONNECTORS_FILE", "connectors.yaml"),
            daily_usd=float(get("CONTEXT_DAILY_USD", "5")),
            worker_daily_usd=float(worker_cap) if worker_cap else None,
            port=int(get("PORT", "8080")),
            public_url=get("CONTEXT_PUBLIC_URL"),
            serve_with_worker=_bool(get("CONTEXT_SERVE_WITH_WORKER")),
            health_dir=get("CONTEXT_HEALTH_DIR", "/tmp/context-engine"),
            environ=e,
        )
        settings.validate()
        return settings

    def validate(self):
        if not _IDENT.match(self.db_schema):
            raise ValueError(f"CONTEXT_DB_SCHEMA must be a plain lower-case identifier, not {self.db_schema!r}")
        if not re.match(r"^[a-z0-9][a-z0-9_-]*$", self.default_group):
            raise ValueError("CONTEXT_DEFAULT_GROUP must be lower-case letters, digits, '-' or '_'")
        if self.storage_backend not in ("local", "s3", "none"):
            raise ValueError("STORAGE_BACKEND must be local, s3 or none")

    def get(self, name, default=None):
        """Any other variable, such as a connector's own setting."""
        value = self.environ.get(name)
        return default if value in (None, "") else value

    def require(self, *names):
        """Raises with every missing name at once."""
        missing = [name for name in names if not self.get(name)]
        if missing:
            raise RuntimeError("Not set: " + ", ".join(missing))

    def neo4j(self):
        """(uri, user, password, database). On AuraDB the database is named after the instance id."""
        if not self.neo4j_uri or not self.neo4j_password:
            raise RuntimeError("NEO4J_URI and NEO4J_PASSWORD must be set")
        aura = re.match(r"^neo4j(\+s|\+ssc)?://([a-z0-9]+)\.databases\.neo4j\.io", self.neo4j_uri)
        database = self.neo4j_database or (aura.group(2) if aura else "neo4j")
        return self.neo4j_uri, self.neo4j_user, self.neo4j_password, database

    def cost_usd(self, input_tokens, output_tokens):
        return ((input_tokens or 0) / 1e6 * self.price_per_m_input
                + (output_tokens or 0) / 1e6 * self.price_per_m_output)


_settings: Settings | None = None


def get_settings(reload=False) -> Settings:
    global _settings
    if _settings is None or reload:
        bootstrap()
        _settings = Settings.from_env()
    return _settings


def set_settings(settings: Settings | None):
    """For tests and embedding: use these settings instead of the environment's."""
    global _settings
    _settings = settings
