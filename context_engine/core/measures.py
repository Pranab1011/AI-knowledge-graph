"""Scorecard measures, as configuration.

A measure is one aggregate by day for one group (a client, a product), read through a read-only
reader. It is declared in a profile (or any YAML) and validated here; the SQL is built by code from
the parts, so a measure can only count or sum, never select a row's contents:

    - group: northwind-clinic      # the memory group it belongs to
      name: enquiries              # lower_snake_case, unique per group
      label: enquiries             # how people read it
      kind: count                  # count | money | ratio
      better: up                   # up | down | neutral
      reader: warehouse            # the read-only reader that holds the table
      table: marts.daily_enquiries
      value: sum(enquiries)        # count(*), count(col), count(distinct col), sum(col), sum(col) / 100.0
      where: "status = 'paid'"     # optional; simple comparisons only
      day: date                    # the day column (default: date)
      day_is_timestamp: false      # true: converted to a day in CONTEXT_TIMEZONE
      group_column: client         # the column holding the group's key there (default: client)
      group_value: northwind       # that key, if it differs from the group (default: the group)
      feed: true                   # reports every day, so a missing day is missing data, not zero
      min_weekly: 20               # below this in both periods a change is noise
      target: {monthly: true}      # optional
    - name: cost_per_enquiry
      kind: ratio
      ratio_of: [ad_spend, enquiries]

Running measures and finding what changed comes with the SQL reader (a later step).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_IDENT = r"[a-z_][a-z0-9_]*"
_TABLE = re.compile(rf"^{_IDENT}(\.{_IDENT})?$")
_COLUMN = re.compile(rf"^{_IDENT}$")
_VALUE = re.compile(
    rf"^(count\(\*\)|count\((distinct\s+)?{_IDENT}\)|sum\({_IDENT}\))(\s*[/*]\s*\d+(\.\d+)?(e\d+)?)?$", re.IGNORECASE)
# A filter: comparisons of a column with a literal, joined by AND/OR.
_COMPARISON = rf"{_IDENT}\s*(=|<>|!=|<|>|<=|>=)\s*('[^']*'|\d+(\.\d+)?)|{_IDENT}\s+(in)\s*\(('[^']*'(\s*,\s*'[^']*')*)\)|{_IDENT}\s+like\s+'[^']*'|{_IDENT}\s+is\s+(not\s+)?null"
_WHERE = re.compile(rf"^({_COMPARISON})(\s+(and|or)\s+({_COMPARISON}))*$", re.IGNORECASE)
# Columns a measure may never name: personal details and message contents.
PERSONAL = ("name", "phone", "email", "mobile", "address", "message", "body", "text", "transcript", "content",
            "comment", "note", "ip", "password", "token")
KINDS = ("count", "money", "ratio")
BETTER = ("up", "down", "neutral")


class MeasureError(ValueError):
    pass


@dataclass(frozen=True)
class Measure:
    group: str
    name: str
    label: str
    kind: str
    better: str
    reader: str = ""
    table: str = ""
    value: str = ""
    where: str = ""
    day: str = "date"
    day_is_timestamp: bool = False
    group_column: str = "client"
    group_value: str = ""
    feed: bool = False
    min_weekly: float = 10
    ratio_of: tuple = ()
    target: dict = field(default_factory=dict)

    def sql(self, timezone="UTC"):
        """SELECT day, value for this group between %(start)s and %(end)s (and %(group)s)."""
        if self.kind == "ratio":
            raise MeasureError(f"{self.name} is a ratio of two other measures and has no SQL of its own")
        if not re.match(r"^[A-Za-z_]+(/[A-Za-z_]+)*$", timezone):
            raise MeasureError(f"bad time zone {timezone!r}")
        day = f"({self.day} AT TIME ZONE '{timezone}')::date" if self.day_is_timestamp else self.day
        extra = f" AND ({self.where})" if self.where else ""
        return (f"SELECT {day} AS day, {self.value} AS value FROM {self.table} "
                f"WHERE {self.group_column} = %(group)s AND {day} BETWEEN %(start)s AND %(end)s{extra} GROUP BY 1")

    @property
    def group_key(self):
        return self.group_value or self.group


def _personal(text):
    words = re.findall(r"[a-z_][a-z0-9_]*", text.lower())
    return [w for w in words if any(w == p or w.startswith(p + "_") or w.endswith("_" + p) for p in PERSONAL)]


def parse_measure(raw, where="measure"):
    if not isinstance(raw, dict):
        raise MeasureError(f"{where}: a measure is a mapping")
    known = set(Measure.__dataclass_fields__)
    unknown = set(raw) - known
    if unknown:
        raise MeasureError(f"{where}: unknown keys {sorted(unknown)}")
    for key in ("group", "name", "kind", "better"):
        if not raw.get(key):
            raise MeasureError(f"{where}: '{key}' is required")
    values = dict(raw)
    values.setdefault("label", values["name"].replace("_", " "))
    values["ratio_of"] = tuple(values.get("ratio_of") or ())
    values["target"] = dict(values.get("target") or {})
    measure = Measure(**values)
    name = f"{measure.group}/{measure.name}"
    if not _NAME.match(measure.name):
        raise MeasureError(f"{name}: name must be lower_snake_case")
    if measure.kind not in KINDS:
        raise MeasureError(f"{name}: kind must be one of {KINDS}")
    if measure.better not in BETTER:
        raise MeasureError(f"{name}: better must be one of {BETTER}")
    if measure.kind == "ratio":
        if len(measure.ratio_of) != 2:
            raise MeasureError(f"{name}: a ratio needs ratio_of: [numerator, denominator]")
        return measure
    if not measure.reader:
        raise MeasureError(f"{name}: 'reader' is required")
    if not _TABLE.match(measure.table):
        raise MeasureError(f"{name}: table must be schema.table or table")
    for column in (measure.day, measure.group_column):
        if not _COLUMN.match(column):
            raise MeasureError(f"{name}: {column!r} is not a plain column name")
    if not _VALUE.match(measure.value.strip()):
        raise MeasureError(f"{name}: value must be count(*), count(col), count(distinct col) or sum(col), "
                           "optionally scaled by a number")
    if measure.where and not _WHERE.match(measure.where.strip()):
        raise MeasureError(f"{name}: where may only compare columns with literal values")
    personal = _personal(" ".join([measure.value, measure.where, measure.day, measure.group_column]))
    if personal:
        raise MeasureError(f"{name}: names personal columns {personal}")
    return measure


def parse_measures(raws):
    measures = [parse_measure(raw, f"measures[{i}]") for i, raw in enumerate(raws or [])]
    seen = set()
    for m in measures:
        if (m.group, m.name) in seen:
            raise MeasureError(f"{m.group}/{m.name} is declared twice")
        seen.add((m.group, m.name))
    by_key = {(m.group, m.name): m for m in measures}
    for m in measures:
        for part in m.ratio_of:
            if (m.group, part) not in by_key:
                raise MeasureError(f"{m.group}/{m.name}: ratio_of names unknown measure {part!r}")
            if by_key[(m.group, part)].kind == "ratio":
                raise MeasureError(f"{m.group}/{m.name}: a ratio of a ratio is not supported")
    return measures
