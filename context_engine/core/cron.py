"""Five-field cron expressions (minute hour day-of-month month day-of-week), in UTC.

Supports ``*``, numbers, ranges ``a-b``, lists ``a,b``, steps ``*/n`` and ``a-b/n``, month and day
names (``jan``, ``mon``), and the shorthands ``@hourly``, ``@daily``, ``@weekly``, ``@monthly``.
As in classic cron, when both day-of-month and day-of-week are restricted, a day matching either counts.
"""

from __future__ import annotations

from datetime import datetime, timedelta

_SHORTHAND = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *",
              "@weekly": "0 0 * * 0", "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *"}
_MONTHS = {name: i for i, name in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_DAYS = {name: i for i, name in enumerate(["sun", "mon", "tue", "wed", "thu", "fri", "sat"])}
_RANGES = [(0, 59, {}), (0, 23, {}), (1, 31, {}), (1, 12, _MONTHS), (0, 7, _DAYS)]


class CronError(ValueError):
    pass


def _value(text, names):
    text = text.lower()
    if text in names:
        return names[text]
    if not text.isdigit():
        raise CronError(f"not a number: {text!r}")
    return int(text)


def _field(text, low, high, names):
    values = set()
    for part in text.split(","):
        step = 1
        if "/" in part:
            part, step_text = part.split("/", 1)
            if not step_text.isdigit() or int(step_text) == 0:
                raise CronError(f"bad step in {text!r}")
            step = int(step_text)
        if part == "*":
            start, end = low, high
        elif "-" in part:
            a, b = part.split("-", 1)
            start, end = _value(a, names), _value(b, names)
        else:
            start = _value(part, names)
            end = high if step > 1 else start
        if not (low <= start <= high and low <= end <= high and start <= end):
            raise CronError(f"{text!r} is outside {low}-{high}")
        values.update(range(start, end + 1, step))
    return values


class Cron:
    def __init__(self, expression):
        self.expression = expression.strip()
        text = _SHORTHAND.get(self.expression.lower(), self.expression)
        parts = text.split()
        if len(parts) != 5:
            raise CronError(f"{expression!r}: a cron expression has 5 fields")
        fields = [_field(p, low, high, names) for p, (low, high, names) in zip(parts, _RANGES, strict=False)]
        self.minutes, self.hours, self.days, self.months, weekdays = fields
        self.weekdays = {d % 7 for d in weekdays}
        self._any_day, self._any_weekday = parts[2] == "*", parts[4] == "*"

    def matches(self, when: datetime):
        if when.minute not in self.minutes or when.hour not in self.hours or when.month not in self.months:
            return False
        return self._day_matches(when)

    def next_after(self, when: datetime, limit_days=366 * 5):
        """The first matching minute strictly after `when`."""
        moment = when.replace(second=0, microsecond=0) + timedelta(minutes=1)
        end = moment + timedelta(days=limit_days)
        while moment < end:
            if moment.month not in self.months:
                moment = (moment.replace(day=1, hour=0, minute=0) + timedelta(days=32)).replace(day=1)
                continue
            if not self._day_matches(moment):
                moment = moment.replace(hour=0, minute=0) + timedelta(days=1)
                continue
            if moment.hour not in self.hours:
                moment = moment.replace(minute=0) + timedelta(hours=1)
                continue
            if self.matches(moment):
                return moment
            moment += timedelta(minutes=1)
        raise CronError(f"{self.expression!r} never matches")

    def _day_matches(self, when):
        day_ok = when.day in self.days
        weekday_ok = (when.isoweekday() % 7) in self.weekdays
        if self._any_day or self._any_weekday:
            return day_ok and weekday_ok
        return day_ok or weekday_ok

    def __repr__(self):
        return f"Cron({self.expression!r})"
