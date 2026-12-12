from datetime import datetime

import pytest

from context_engine.core.cron import Cron, CronError


def at(text):
    return datetime.fromisoformat(text)


def test_fields():
    cron = Cron("*/15 3,13 * * mon-fri")
    assert cron.matches(at("2026-03-02 03:30"))       # a Monday
    assert not cron.matches(at("2026-03-02 03:31"))
    assert not cron.matches(at("2026-03-01 03:30"))   # a Sunday
    assert not cron.matches(at("2026-03-02 04:00"))


def test_shorthands_and_sunday_as_seven():
    assert Cron("@daily").matches(at("2026-03-02 00:00"))
    assert Cron("0 0 * * 7").matches(at("2026-03-01 00:00"))
    assert Cron("0 0 * * sun").matches(at("2026-03-01 00:00"))


def test_day_of_month_or_day_of_week_when_both_given():
    cron = Cron("0 9 1 * mon")
    assert cron.matches(at("2026-04-01 09:00"))   # the 1st, a Wednesday
    assert cron.matches(at("2026-03-02 09:00"))   # a Monday
    assert not cron.matches(at("2026-03-03 09:00"))


def test_next_after():
    assert Cron("0 3,13 * * *").next_after(at("2026-03-02 03:00")) == at("2026-03-02 13:00")
    assert Cron("30 2 1 * *").next_after(at("2026-03-02 00:00")) == at("2026-04-01 02:30")
    assert Cron("0 0 29 2 *").next_after(at("2026-03-01 00:00")) == at("2028-02-29 00:00")


@pytest.mark.parametrize("text", ["* * * *", "60 * * * *", "*/0 * * * *", "a * * * *", "5-1 * * * *"])
def test_bad_expressions(text):
    with pytest.raises(CronError):
        Cron(text)
