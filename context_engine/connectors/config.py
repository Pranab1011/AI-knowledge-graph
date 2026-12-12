"""Which connectors are on, and their options.

``connectors.yaml`` (``CONNECTORS_FILE``) holds each connector's options; ``enabled: true`` turns it on:

    connectors:
      dummy:
        enabled: true
        schedule: "*/30 * * * *"    # cron, UTC; default: the connector's own
        daily_usd: 0.50             # model spend cap for this connector per day
        settings:                   # non-secret settings only; secrets come from the environment
          DUMMY_ITEMS: 3

``CONNECTORS=a,b`` in the environment, when set, decides exactly which are on (``CONNECTORS=`` turns
them all off), and the file still supplies their options. Nothing is on by default.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .base import Setting


class ConfigError(ValueError):
    pass


@dataclass
class ConnectorOptions:
    name: str
    enabled: bool = False
    schedule: str | None = None
    daily_usd: float | None = None
    settings: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)   # anything else, for the connector to read


def read_file(path):
    path = Path(path)
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    connectors = data.get("connectors", {}) if isinstance(data, dict) else None
    if not isinstance(connectors, dict):
        raise ConfigError(f"{path}: expected a 'connectors:' mapping")
    return connectors


def load_options(settings):
    """{name: ConnectorOptions} for every connector named in the file or in CONNECTORS."""
    raw = read_file(settings.connectors_file)
    options = {}
    for name, spec in raw.items():
        spec = spec or {}
        if not isinstance(spec, dict):
            raise ConfigError(f"connectors.{name}: expected a mapping")
        known = {"enabled", "schedule", "daily_usd", "settings"}
        options[name] = ConnectorOptions(
            name=name,
            enabled=bool(spec.get("enabled", False)),
            schedule=spec.get("schedule"),
            daily_usd=float(spec["daily_usd"]) if spec.get("daily_usd") is not None else None,
            settings={str(k): v for k, v in (spec.get("settings") or {}).items()},
            options={k: v for k, v in spec.items() if k not in known},
        )
    if settings.connectors is not None:
        wanted = set(settings.connectors)
        for name in wanted:
            options.setdefault(name, ConnectorOptions(name=name))
        for name, option in options.items():
            option.enabled = name in wanted
    return options


def enabled_names(settings):
    return sorted(name for name, option in load_options(settings).items() if option.enabled)


@dataclass
class Resolved:
    values: dict
    missing: list            # required settings with no value
    misplaced: list          # secrets found in connectors.yaml (ignored)


def resolve_settings(declared, option, settings):
    """A connector's setting values: the environment first, then (non-secret only) connectors.yaml, then defaults."""
    values, missing, misplaced = {}, [], []
    for setting in declared:
        setting = setting if isinstance(setting, Setting) else Setting(str(setting))
        value = settings.get(setting.name)
        in_file = option.settings.get(setting.name) if option else None
        if value is None and in_file is not None:
            if setting.secret:
                misplaced.append(setting.name)
            else:
                value = str(in_file)
        if value is None:
            value = setting.default
        if value is None and setting.required:
            missing.append(setting.name)
        values[setting.name] = value
    return Resolved(values, missing, misplaced)
