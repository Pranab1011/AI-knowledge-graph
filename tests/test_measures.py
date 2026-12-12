import pytest

from ai_knowledge_graph.core.measures import MeasureError, parse_measure, parse_measures
from ai_knowledge_graph.core.profile import load_profile

BASE = {"group": "harbor-books", "name": "paid_orders", "kind": "count", "better": "up", "reader": "warehouse",
        "table": "public.orders", "value": "count(*)"}


def m(**changes):
    return parse_measure({**BASE, **changes})


def test_sql_is_built_from_parts_and_only_aggregates():
    measure = m(where="status = 'paid'", day="paid_at", day_is_timestamp=True)
    sql = measure.sql("Europe/Lisbon")
    assert sql == ("SELECT (paid_at AT TIME ZONE 'Europe/Lisbon')::date AS day, count(*) AS value FROM public.orders "
                   "WHERE client = %(group)s AND (paid_at AT TIME ZONE 'Europe/Lisbon')::date BETWEEN %(start)s AND %(end)s"
                   " AND (status = 'paid') GROUP BY 1")
    assert m(value="sum(amount_cents) / 100.0").value == "sum(amount_cents) / 100.0"
    assert m(group_value="hb").group_key == "hb"


@pytest.mark.parametrize("changes", [
    {"value": "customer_email"},
    {"value": "sum(x); drop table y"},
    {"value": "max(total)"},
    {"value": "count(phone)"},
    {"where": "status = 'paid'; delete from orders"},
    {"where": "note = 'x'"},
    {"where": "1=1 or (select true)"},
    {"table": "orders; drop"},
    {"day": "paid_at::date"},
    {"kind": "average"},
    {"better": "sideways"},
    {"name": "Paid Orders"},
    {"reader": ""},
    {"surprise": 1},
])
def test_anything_but_a_plain_aggregate_is_refused(changes):
    with pytest.raises(MeasureError):
        m(**changes)


def test_ratios_need_two_known_plain_measures():
    spend = {**BASE, "name": "spend", "kind": "money", "better": "neutral", "value": "sum(spend)"}
    ratio = {"group": "harbor-books", "name": "cost_per_order", "kind": "ratio", "better": "down",
             "ratio_of": ["spend", "paid_orders"]}
    measures = parse_measures([BASE, spend, ratio])
    assert measures[2].ratio_of == ("spend", "paid_orders")
    with pytest.raises(MeasureError, match="unknown measure"):
        parse_measures([BASE, ratio])
    with pytest.raises(MeasureError, match="twice"):
        parse_measures([BASE, BASE])
    with pytest.raises(MeasureError, match="no SQL"):
        measures[2].sql()


def test_the_example_profiles_measures_are_valid():
    measures = parse_measures(load_profile("examples/agency").measures)
    assert {m.name for m in measures} == {"enquiries", "ad_spend", "cost_per_enquiry", "paid_orders"}
