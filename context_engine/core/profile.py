"""Profiles: what a memory may contain and how its facts age.

A profile gives Graphiti its entity types, relation types and the written instructions the model
follows when it turns an event into facts, and gives the engine its ageing rules, whether money
amounts are masked, the MCP server's instructions and, optionally, scorecard measures.

``CONTEXT_PROFILE`` chooses one:

- ``default`` (or the name of any YAML file in ``context_engine/profiles/``, such as ``examples/agency``);
- a path to a YAML file of your own;
- ``package.module:attribute``, a ``Profile`` (or a dict in the YAML shape) from your own code, so a
  private deployment can keep its profile out of this repository.

Facts are classed by how they age. Durable ones (lessons, preferences, constraints, decisions) are never
ranked down for being old. Volatile ones (status, next steps, owners) are flagged "check live" once older
than ``CONTEXT_STALE_AFTER_DAYS``. The class comes from markers in the relation's name.
"""

from __future__ import annotations

import importlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel, create_model

BUILTIN = Path(__file__).resolve().parents[1] / "profiles"
_TYPE_NAME = re.compile(r"^[A-Z][A-Za-z0-9]*$")
_RELATION = re.compile(r"^[A-Z][A-Z0-9_]*$")

DEFAULT_DURABLE = ("LEARN", "PREFER", "CONSTRAIN", "DECID", "REJECT", "TESTED", "VERDICT", "FAILED", "AVOID", "WANTS")
DEFAULT_VOLATILE = ("STATUS", "NEXT", "WAITING", "OWNS", "OWNER", "ASSIGN", "BLOCK", "WORKS_ON", "WORKING_ON",
                    "STAGE", "DUE", "PLANS", "PROMISED")

DEFAULT_SERVER_INSTRUCTIONS = """\
A shared memory of people, decisions, work and what happened, with the source and date of every fact.
Check memory first with `recall`. When you learn something worth keeping (a decision and its reason, a
preference, a lesson, who someone is), save it with `remember`. Cite the fact ids and sources you used.
Facts marked "check live" may be out of date: confirm them at their source before relying on them.
Fix a wrong fact with `correct`; nothing is deleted.
"""


class ProfileError(ValueError):
    pass


@dataclass
class Profile:
    name: str
    extraction_instructions: str
    entity_types: dict = field(default_factory=dict)       # {name: pydantic model; its docstring describes it}
    edge_types: dict = field(default_factory=dict)         # {RELATION: pydantic model}
    edge_type_map: dict = field(default_factory=dict)      # {(source type, target type): [RELATION, ...]}
    description: str = ""
    group_label: str = "group"                             # what a memory partition is called: client, project ...
    mask_amounts: bool = False
    durable: tuple = DEFAULT_DURABLE
    volatile: tuple = DEFAULT_VOLATILE
    server_instructions: str = DEFAULT_SERVER_INSTRUCTIONS
    measures: list = field(default_factory=list)           # raw measure configs; see core.measures

    def ageing(self, relation_name):
        """'durable', 'volatile' or 'normal' for a relation name such as NEXT_STEP or LEARNED."""
        name = (relation_name or "").upper()
        if any(marker in name for marker in self.durable):
            return "durable"
        if any(marker in name for marker in self.volatile):
            return "volatile"
        return "normal"

    def graphiti_kwargs(self):
        return {
            "entity_types": self.entity_types or None,
            "edge_types": self.edge_types or None,
            "edge_type_map": self.edge_type_map or None,
            "custom_extraction_instructions": self.extraction_instructions or None,
        }


def _model(name, description):
    # No attribute fields on purpose: Graphiti makes one extra model call per entity for every typed
    # field, and the same detail is already kept in the facts around the entity.
    return create_model(name, __doc__=description.strip(), __base__=BaseModel)


def from_dict(data, team=(), source="profile"):
    """Builds a Profile from the YAML shape. Raises ProfileError naming what is wrong."""
    if not isinstance(data, dict):
        raise ProfileError(f"{source}: a profile is a mapping")
    name = data.get("name") or source
    entities = data.get("entities") or {}
    relations = data.get("relations") or {}
    entity_types = {}
    for type_name, description in entities.items():
        if not _TYPE_NAME.match(str(type_name)):
            raise ProfileError(f"{source}: entity type {type_name!r} must be CamelCase")
        entity_types[type_name] = _model(type_name, str(description or type_name))
    edge_types, edge_type_map = {}, {}
    for relation, spec in relations.items():
        if not _RELATION.match(str(relation)):
            raise ProfileError(f"{source}: relation {relation!r} must be UPPER_SNAKE_CASE")
        spec = spec if isinstance(spec, dict) else {"description": spec}
        class_name = "".join(part.title() for part in relation.split("_"))
        edge_types[relation] = _model(class_name, str(spec.get("description") or relation))
        for pair in spec.get("between") or []:
            if not (isinstance(pair, (list, tuple)) and len(pair) == 2):
                raise ProfileError(f"{source}: {relation}.between takes [Source, Target] pairs")
            for end in pair:
                if end not in entity_types and end != "Entity":
                    raise ProfileError(f"{source}: {relation} names unknown entity type {end!r}")
            edge_type_map.setdefault(tuple(pair), []).append(relation)
    ageing = data.get("ageing") or {}
    team_text = ", ".join(team) if team else "not listed"
    instructions = str(data.get("extraction_instructions") or "").replace("{team}", team_text)
    profile = Profile(
        name=name,
        description=str(data.get("description") or "").strip(),
        extraction_instructions=instructions,
        entity_types=entity_types,
        edge_types=edge_types,
        edge_type_map=edge_type_map,
        group_label=str(data.get("group_label") or "group"),
        mask_amounts=bool(data.get("mask_amounts", False)),
        durable=tuple(m.upper() for m in ageing.get("durable", DEFAULT_DURABLE)),
        volatile=tuple(m.upper() for m in ageing.get("volatile", DEFAULT_VOLATILE)),
        server_instructions=str(data.get("server_instructions") or DEFAULT_SERVER_INSTRUCTIONS).replace("{team}", team_text),
        measures=list(data.get("measures") or []),
    )
    if profile.measures:
        from .measures import parse_measures

        parse_measures(profile.measures)  # fail at load, not at the first run
    return profile


def builtin_profiles():
    return sorted(str(p.relative_to(BUILTIN).with_suffix("")) for p in BUILTIN.rglob("*.yaml"))


def load_profile(spec="default", team=()):
    spec = (spec or "default").strip()
    if ":" in spec and not spec.endswith((".yaml", ".yml")) and not Path(spec).exists():
        module_name, _, attribute = spec.partition(":")
        value = getattr(importlib.import_module(module_name), attribute)
        if callable(value) and not isinstance(value, (Profile, dict)):
            value = value()
        return value if isinstance(value, Profile) else from_dict(value, team, spec)
    path = Path(spec)
    if not path.suffix:
        path = BUILTIN / f"{spec}.yaml"
        if not path.exists():
            raise ProfileError(f"No built-in profile {spec!r}. Built in: {', '.join(builtin_profiles())}")
    elif not path.exists():
        raise ProfileError(f"Profile file {spec} does not exist")
    return from_dict(yaml.safe_load(path.read_text(encoding="utf-8")), team, str(spec))


_current: Profile | None = None


def get_profile(reload=False) -> Profile:
    global _current
    if _current is None or reload:
        from ..settings import get_settings

        settings = get_settings()
        _current = load_profile(settings.profile, settings.team)
    return _current


def set_profile(profile: Profile | None):
    global _current
    _current = profile
