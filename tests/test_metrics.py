"""Метрики счёта не меняют исходные транзакции или их оценки."""

from math import log, log2, sqrt

import pandas as pd
import pytest

from core.metrics import AccountMetrics, account_metrics
from tests.conftest import make_df, make_tx


def transfer(key, time, sender, receiver, amount=100):
    return make_tx(key, "2026-12-01 " + time, sender, receiver, amount)


def test_latest_incoming_unique_outgoing_and_strict_window():
    frame = make_df([
        transfer("in1", "10:00:00", "first", "middle"),
        transfer("in2", "10:05:00", "second", "middle"),
        transfer("in3", "10:10:00", "second", "middle"),
        transfer("same", "10:00:00", "middle", "end"),
        transfer("out1", "10:20:00", "middle", "end", 30),
        transfer("self", "10:45:00", "middle", "middle", 500),
        transfer("out2", "11:10:00", "middle", "end", 60),
        transfer("late", "11:10:01", "middle", "end", 500),
    ])
    frame["risk_score"] = 75
    original = frame.copy()
    metrics = account_metrics(frame, "middle")
    assert metrics.ptr == pytest.approx(0.3)
    assert metrics.pause_minutes == 35
    assert metrics.d_in == 2
    assert metrics.rush_index == pytest.approx(0.3 * log2(3) / log(36))
    assert metrics.betweenness == pytest.approx(2 / 6)
    assert metrics == account_metrics(frame.sample(frac=1, random_state=7), "middle")
    pd.testing.assert_frame_equal(frame, original)


def test_subminute_pause_and_caps():
    frame = make_df([
        transfer("in", "08:00:00", "a", "b", 100),
        transfer("out", "08:00:30", "b", "c", 200),
    ])
    metrics = account_metrics(frame, "b")
    assert metrics.ptr == 1
    assert metrics.pause_minutes == 0.5
    assert metrics.rush_index == pytest.approx(1 / log(2))
    assert metrics.pause_cv is None


def test_no_fast_transfers_and_equal_shortest_paths():
    frame = make_df([
        transfer("in", "08:00:00", "a", "b"),
        transfer("out", "10:00:00", "b", "c"),
        transfer("other-in", "08:00:00", "a", "d"),
        transfer("other-out", "10:00:00", "d", "c"),
        transfer("again", "12:00:00", "d", "c"),
    ])
    metrics = account_metrics(frame, "b")
    assert metrics.ptr == metrics.rush_index == 0
    assert metrics.pause_minutes is None
    assert metrics.betweenness == pytest.approx(0.5 / 6)
    assert account_metrics(frame, "c").d_in == 2
    assert account_metrics(frame, "c").betweenness == 0


@pytest.mark.parametrize(("minutes", "expected"), [
    ([0, 1, 3, 6], sqrt(2 / 3) / 2),
    ([0, 1, 3], None),
    ([1, 1, 1, 1], None),
    ([1, 2, 3, 4], 0),
    ([], None),
])
def test_no_income_and_cv(minutes, expected):
    frame = make_df([transfer(str(i), f"08:{minute:02}:00", "a", "b")
                     for i, minute in enumerate(minutes)])
    metrics = account_metrics(frame, "a")
    assert metrics.ptr == metrics.rush_index == metrics.d_in == 0
    assert metrics.pause_minutes is None
    if expected is None:
        assert metrics.pause_cv is None
    else:
        assert metrics.pause_cv == pytest.approx(expected)
    assert account_metrics(frame, "absent") == AccountMetrics(0, None, 0, None, 0, 0)
