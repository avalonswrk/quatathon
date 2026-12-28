"""Два новых правила и неизменность предыдущего скоринга."""
from dataclasses import replace
from hashlib import sha256

import pytest

from core.config import (
    CITY_COORDS, DEFAULT_CONFIG, RULE_AMOUNT_SPIKE, RULE_IMPOSSIBLE_TRAVEL,
)
from core.load import load_transactions
from core.rules import _distance_km
from core.score import analyze_transactions
from export import DEMO_FILE, RESULTS_FILE, results_csv
from tests.conftest import make_df, make_tx


def history(amount, city="Алматы", previous="Алматы", time="10:15", age=300, n=3):
    rows = [make_tx(f"old-{i}", f"2026-01-01 10:0{i}", "sender", "shop", 10000,
                    city=previous if i == n - 1 else "Алматы") for i in range(n)]
    rows.append(make_tx("now", f"2026-01-01 {time}", "sender", "recipient",
                        amount, city=city, age_days=age))
    return rows


def current(rows, config=DEFAULT_CONFIG):
    result = analyze_transactions(make_df(rows[::-1]), config)
    return result.transactions.set_index("transaction_id").loc["now"]


@pytest.mark.parametrize("amount,city,previous,expected", [
    (20000, "Астана", "Алматы", 75), (19999, "Астана", "Алматы", 0),
    (40000, "АСТАНА", "Алматы", 75), (20000, "неизвестно", "Алматы", 0),
    (20000, "Астана", "неизвестно", 0), (20000, "алматы", "Алматы", 0),
])
def test_adjacent_only(amount, city, previous, expected):
    rows = history(amount, city, previous)
    r = current(rows)
    assert r.risk_score == expected
    assert r.helper_score == 0
    result = analyze_transactions(make_df(rows))
    assert result.transactions.loc[result.transactions.transaction_id != "now", "risk_score"].max() == 0
    if expected:
        assert "км/ч" in r.reasons_text and "old-2" in r.reasons_text
        assert r.main_rule == "Невозможное перемещение"


def test_speed_is_strict_and_zero_pause_is_undefined():
    rows = history(20000, "Астана", time="11:02")
    distance = _distance_km(CITY_COORDS["алматы"], CITY_COORDS["астана"])
    assert current(rows, replace(DEFAULT_CONFIG, travel_speed_kmh=distance)).risk_score == 0
    assert current(rows, replace(DEFAULT_CONFIG, travel_speed_kmh=distance - .01)).risk_score == 75
    tied = history(20000, "Астана", time="10:02")
    tied[2]["transaction_id"] = "before"  # при равных датах сортировка по ID
    assert current(tied).risk_score == 0
    assert current(history(20000, "Астана", time="18:00")).risk_score == 0


def test_median_excludes_current_payment_and_includes_later_ones():
    rows = history(100000)
    rows[2]["timestamp"] = "2026-01-02 10:00"
    rows[2]["amount"] = 40000
    assert current(rows).risk_score == 70
    rows[1]["amount"] = 10001
    assert current(rows).risk_score == 15


@pytest.mark.parametrize("amount,others,expected", [
    (99999, 0, 15), (100000, 0, 70), (100000, 8, 70), (100000, 9, 15),
])
def test_spike_unique_payers(amount, others, expected):
    rows = history(amount)
    for i in range(others):
        for j in range(2):
            rows.append(make_tx(f"payer-{i}-{j}", "2026-01-10 10:00", f"p{i}", "recipient", 2500))
    r = current(rows)
    assert r.risk_score == expected
    if expected == 70:
        assert r.main_rule == "Резкий выброс суммы"
        assert r.helper_score == 0 and len(r.reasons) == 1


def test_overlapping_travel_and_spike_only_once():
    rows = history(100000, "Астана", age=2)
    r = current(rows)
    assert (r.main_rule_score, r.helper_score, r.risk_score) == (75, 10, 85)
    assert set(r.triggered_rules) == {"Невозможное перемещение", "Резкий выброс суммы", "Молодой счёт"}
    assert current(history(100000, "Астана", n=2)).risk_score == 0


def test_only_nine_changes_to_baseline():
    data = load_transactions(DEMO_FILE).df
    old = analyze_transactions(data, replace(DEFAULT_CONFIG, amount_history_min_count=len(data)))
    assert sha256(results_csv(old.transactions)).hexdigest() == "a3c55e38aefc87b137839e1d8a2cc553c6141c6b07511854843022f85d32a582"
    new = analyze_transactions(data)
    a = old.transactions.set_index("transaction_id").risk_score
    b = new.transactions.set_index("transaction_id").risk_score.reindex(a.index)
    assert b[a != b].to_dict() == {
        "T000181": 75, "T000386": 75, "T000583": 75, "T000800": 75,
        "T000315": 70, "T000365": 70, "T000507": 70, "T000569": 70, "T000904": 70,
    }
    assert a.ge(70).sum() == 91 and b.ge(70).sum() == 100
    assert results_csv(new.transactions) == RESULTS_FILE.read_bytes()
    assert sum(f.rule_id == RULE_IMPOSSIBLE_TRAVEL for f in new.findings) == 4
    assert sum(f.rule_id == RULE_AMOUNT_SPIKE for f in new.findings) == 16
