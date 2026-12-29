"""Проверки свойств ранжирования v2 без привязки к отдельным демо-счетам."""

from itertools import product
from math import prod

import pytest

from core.config import DEFAULT_CONFIG
from core.flow import Flow
from core.score import analyze_transactions
from core.signals import combine, movement, rank
from tests.conftest import make_df, make_tx


def factors(amount, delay, length, retained=.8):
    s, heat, path = movement(amount, Flow(covered=.75, t_out=delay, length=length, retained=retained))
    values = dict.fromkeys(dict(DEFAULT_CONFIG.signal_weights), 0.)
    values.update({"Размер": s, "Жар": heat, "Путь": path})
    return combine(values)[1]


@pytest.mark.parametrize("main", [False, True])
def test_faster_larger_longer(main):
    for amount, delay, length in product([8000, 50_000, 350_000, 2_000_000], [0, 15, 120], [1, 3, 7]):
        base = rank(factors(amount, delay, length), main)
        assert base >= rank(factors(amount, delay + 10, length), main)
        assert base <= rank(factors(amount * 2, delay, length), main)
        assert base <= rank(factors(amount, delay, length + 1), main)


def test_heat_half_life_and_no_double_counting():
    assert movement(1000000, Flow(covered=.6, t_out=60, forwarded=.4, t_next=0))[1] == .4
    assert movement(1000000, Flow(covered=.6, t_out=60))[1] == .3
    assert movement(10000, Flow(covered=1., t_out=0))[1] == 0.
    assert movement(100000, Flow(length=3, retained=.8))[2] == pytest.approx(.51 * .8)


def test_bounds_and_contributions():
    cfg = DEFAULT_CONFIG
    assert all(0 < w < 1 for _, w in cfg.signal_weights)
    assert rank(0, True) == 70 and rank(1., True) == 99
    assert rank(0, False) == 0 and rank(1., False) == 69
    weighted, z = combine(dict.fromkeys(dict(cfg.signal_weights), 1.))
    assert z == pytest.approx(1 - prod(1-w for w in weighted.values()))
    assert 0 < z < 1
    rows = [
        make_tx("a", "2026-01-01 02:00", "origin", "middle", 130000, age_days=3),
        make_tx("b", "2026-01-01 02:00", "middle", "end", 130000),
    ]
    a = analyze_transactions(make_df(rows[::-1]))
    assert a.signals["a"].typical is None and a.flows["b"].t_out == 0
    for tx in a.transactions.itertuples():
        signal = a.signals[tx.transaction_id]
        assert all(0 <= v <= 1 for v in signal.values.values())
        assert sum(signal.contributions(tx.helper_score).values()) == pytest.approx(tx.risk_score - 70)
        assert tx.risk_score == 70 + round(29 * signal.z)


def test_history_new_pair_and_context_alone():
    rows = [make_tx(str(i), f"2026-01-01 01:0{i}", "a", "b", 100000,
                    age_days=2, city="Алматы" if i == 0 else "Астана") for i in range(2)]
    a = analyze_transactions(make_df(rows))
    first, second = a.signals["0"], a.signals["1"]
    assert first.values["Новый получатель"] == 0 == second.values["Новый получатель"]
    assert first.values["География"] == 0 < second.values["География"]
    assert second.values["Контекст"] > 0
    assert second.typical == pytest.approx(100000) and second.observations == 1
    assert a.transactions.risk_score.max() < 70


def test_recent_frequency_and_log_mad_are_monotone_for_spike():
    rows = [make_tx(f"old{i}", f"2026-01-0{i+1} 10:00", "a", "b", 15000) for i in range(5)]
    rows += [make_tx(f"n{i}", f"2026-01-06 10:0{i}", "a", "b", v)
             for i, v in enumerate([15000, 15000, 50000, 125000])]
    signals = analyze_transactions(make_df(rows)).signals
    assert signals["n0"].values["Всплеск"] == 0 < signals["n3"].values["Всплеск"]
    assert signals["n0"].values["История"] == 0 < signals["n2"].values["История"] < signals["n3"].values["История"]
