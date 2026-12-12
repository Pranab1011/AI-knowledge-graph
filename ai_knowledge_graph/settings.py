"""Settings, read from the environment.

Highest first: Doppler, real environment variables, then a ``.env`` file.
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

log = logging.getLogger("ai_knowledge_graph.settings")

DOPPLER_URL = "https://api.doppler.com/v3/configs/config/secrets/download"
SQL_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
GROUP_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def read_env_file(path):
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
    """Returns the names it added; variables already set are left alone."""
    environ = os.environ if environ is None else environ
    path = path or environ.get("CONTEXT_ENV_FILE") or Path.cwd() / ".env"
    added = []
    for key, value in read_env_file(path).items():
        if key not in environ:
            environ[key] = value
            added.append(key)
    return added


def load_doppler(environ=None, get=httpx.get, attempts=3, sleep=time.sleep):
    """Copies a Doppler config's secrets over the environment and returns their names.

    Startup must not depend on Doppler being up, so a failure only logs a warning."""
    environ = os.environ if environ is None else environ
    token_var = environ.get("CONTEXT_DOPPLER_TOKEN_VAR", "DOPPLER_TOKEN")
    token = environ.get(token_var)
    if not token:
        return []
    for attempt in range(1, attempts + 1):
        try:
            response = get(DOPPLER_URL, params={"format": "json"},
                           headers={"Authorization": f"Bearer {token}"}, timeout=10)
            response.raise_for_status()
            secrets = response.json()
            break
        except Exception as error:
            if attempt == attempts:
                # Only the type: the message could include the request, and so the token.
                log.warning("Doppler could not be read (%s); using the variables already set", type(error).__name__)
                return []
            sleep(2 * attempt)
    names = [name for name in secrets if not name.startswith("DOPPLER_")]
    for name in names:
        environ[name] = str(secrets[name])
    return names


_loaded = False
FROM_DOPPLER: list[str] = []


def bootstrap():
    global _loaded, FROM_DOPPLER
    if _loaded:
        return
    # Doppler first, so a token in .env never starts a fetch and local runs stay local.
    FROM_DOPPLER = load_doppler()
    load_env_file()
    _loaded = True


def _list(value):
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def _bool(value):
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    database_url: str | None = None
    db_schema: str = "context"
    neo4j_uri: str | None = None
    neo4j_user: str = "neo4j"
    neo4j_password: str | None = None
    neo4j_database: str | None = None
    anthropic_api_key: str | None = None
    voyage_api_key: str | None = None
    model: str = "claude-haiku-5-5"
    effort: str = "high"
    embedding_model: str = "voyage-4"
    embedding_dimensions: int = 1024
    price_per_m_input: float = 0.10
    price_per_m_output: float = 0.50
    profile: str = "default"
    default_group: str = "main"
    stale_after_days: int = 14
    team: list[str] = field(default_factory=list)
    timezone: str = "UTC"
    storage_backend: str = "local"            # local | s3 | none
    storage_path: str = "./data/objects"
    s3_bucket: str | None = None
    s3_endpoint_url: str | None = None
    s3_region: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    s3_prefix: str = ""
    connectors: list[str] | None = None       # None: connectors.yaml decides
    connectors_file: str = "connectors.yaml"
    daily_usd: float = 5.0                    # all connectors together
    worker_daily_usd: float | None = None     # None: no cap
    port: int = 8080
    serve_with_worker: bool = False
    health_dir: str = "/tmp/ai-knowledge-graph"
    environ: dict = field(default_factory=dict, repr=False)

    @classmethod
    def from_env(cls, environ=None):
        e = dict(os.environ if environ is None else environ)
        get = e.get
        connectors = get("CONNECTORS")
        worker_cap = get("CONTEXT_WORKER_DAILY_USD")
        settings = cls(
            database_url=get("CONTEXT_DATABASE_URL") or get("DATABASE_URL"),
            db_schema=get("CONTEXT_DB_SCHEMA", cls.db_schema),
            neo4j_uri=get("NEO4J_URI"),
            neo4j_user=get("NEO4J_USER") or get("NEO4J_USERNAME") or cls.neo4j_user,
            neo4j_password=get("NEO4J_PASSWORD"),
            neo4j_database=get("NEO4J_DATABASE"),
            anthropic_api_key=get("ANTHROPIC_API_KEY"),
            voyage_api_key=get("VOYAGE_API_KEY"),
            model=get("CONTEXT_MODEL", cls.model),
            effort=get("CONTEXT_EFFORT", cls.effort),
            embedding_model=get("CONTEXT_EMBEDDING_MODEL", cls.embedding_model),
            embedding_dimensions=int(get("CONTEXT_EMBEDDING_DIMENSIONS", cls.embedding_dimensions)),
            price_per_m_input=float(get("CONTEXT_PRICE_INPUT", cls.price_per_m_input)),
            price_per_m_output=float(get("CONTEXT_PRICE_OUTPUT", cls.price_per_m_output)),
            profile=get("CONTEXT_PROFILE", cls.profile),
            default_group=get("CONTEXT_DEFAULT_GROUP", cls.default_group),
            stale_after_days=int(get("CONTEXT_STALE_AFTER_DAYS", cls.stale_after_days)),
            team=_list(get("CONTEXT_TEAM")),
            timezone=get("CONTEXT_TIMEZONE", cls.timezone),
            storage_backend=get("STORAGE_BACKEND", cls.storage_backend).lower(),
            storage_path=get("STORAGE_PATH", cls.storage_path),
            s3_bucket=get("S3_BUCKET"),
            s3_endpoint_url=get("S3_ENDPOINT_URL"),
            s3_region=get("S3_REGION"),
            s3_access_key_id=get("S3_ACCESS_KEY_ID"),
            s3_secret_access_key=get("S3_SECRET_ACCESS_KEY"),
            s3_prefix=get("S3_PREFIX", cls.s3_prefix),
            connectors=_list(connectors) if connectors is not None else None,
            connectors_file=get("CONNECTORS_FILE", cls.connectors_file),
            daily_usd=float(get("CONTEXT_DAILY_USD", cls.daily_usd)),
            worker_daily_usd=float(worker_cap) if worker_cap else None,
            port=int(get("PORT", cls.port)),
            serve_with_worker=_bool(get("CONTEXT_SERVE_WITH_WORKER")),
            health_dir=get("CONTEXT_HEALTH_DIR", cls.health_dir),
            environ=e,
        )
        settings.validate()
        return settings

    def validate(self):
        if not SQL_NAME.match(self.db_schema):
            raise ValueError(f"CONTEXT_DB_SCHEMA must be a plain lower-case identifier, not {self.db_schema!r}")
        if not GROUP_KEY.match(self.default_group):
            raise ValueError("CONTEXT_DEFAULT_GROUP must be lower-case letters, digits, '-' or '_'")
        if self.storage_backend not in ("local", "s3", "none"):
            raise ValueError("STORAGE_BACKEND must be local, s3 or none")

    def get(self, name, default=None):
        """Any other variable, such as a connector's own. An empty value counts as unset."""
        value = self.environ.get(name)
        return default if value in (None, "") else value

    def neo4j(self):
        """(uri, user, password, database)."""
        if not self.neo4j_uri or not self.neo4j_password:
            raise RuntimeError("NEO4J_URI and NEO4J_PASSWORD must be set")
        # AuraDB names the database after the instance id.
        aura = re.match(r"^neo4j(\+s|\+ssc)?://([a-z0-9]+)\.databases\.neo4j\.io", self.neo4j_uri)
        database = self.neo4j_database or (aura.group(2) if aura else "neo4j")
        return self.neo4j_uri, self.neo4j_user, self.neo4j_password, database

    def cost_usd(self, input_tokens, output_tokens):
        return ((input_tokens or 0) / 1e6 * self.price_per_m_input
                + (output_tokens or 0) / 1e6 * self.price_per_m_output)


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        bootstrap()
        _settings = Settings.from_env()
    return _settings


def set_settings(settings: Settings | None):
    global _settings
    _settings = settings
