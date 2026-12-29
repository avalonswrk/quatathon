"""Инварианты распределения денег и границы окна FIFO."""

from dataclasses import replace

import pandas as pd
import pytest

from core.config import DEFAULT_CONFIG
from core.flow import Flow, compute_flows, connected_ids
from core.load import load_transactions
from export import DEMO_FILE
from tests.conftest import make_df, make_tx


def tx(key, minute, sender, receiver, amount):
    stamp = pd.Timestamp("2026-11-01") + pd.Timedelta(minutes=minute)
    return make_tx(key, str(stamp), sender, receiver, amount)


def test_demo_flow_and_whole_component():
    flows = compute_flows(load_transactions(DEMO_FILE).df)
    flow = flows["T000803"]
    assert len(flows) == 1000
    assert flow.covered == pytest.approx(5000 / 900000)
    assert flow.forwarded == pytest.approx(.97)
    assert flow.length == 3 and flow.retained == pytest.approx(846900 / 900000)
    expected = ("T000803", "T000804", "T000805", "T000806", "T000808", "T000809", "T000810")
    for key in expected:
        assert connected_ids(flows, key) == expected
    assert "T000799" in connected_ids(flows, "T000803", min_share=0)
    assert connected_ids(flows, "missing") == ()


def test_one_receipt_cannot_cover_more_than_its_value():
    df = make_df([
        tx("in", 0, "a", "b", .3),
        tx("first", 10, "b", "c", .1),
        tx("second", 20, "b", "d", .3),
        tx("third", 30, "b", "e", .2),
    ])
    flows = compute_flows(df)
    assert flows["in"].forwarded == 1
    assert flows["in"].t_next == pytest.approx((10 + 2 * 20) / 3)
    assert flows["first"].covered == 1
    assert flows["second"].covered == pytest.approx(2 / 3)
    assert flows["third"].covered == 0 and flows["third"].t_out is None
    assert flows["in"].following == ("first", "second")


def test_fifo_order_weighted_pause_and_paths_after_merging():
    df = make_df([
        tx("older", 0, "a", "b", 80),
        tx("newer", 10, "c", "b", 50),
        tx("combined", 20, "b", "d", 120),
        tx("branch1", 30, "d", "e", 70),
        tx("branch2", 40, "d", "f", 30),
        tx("end", 50, "e", "g", 60),
        tx("last", 60, "b", "h", 15),
    ])
    flows = compute_flows(df)
    assert flows == compute_flows(df.iloc[::-1])
    assert flows["combined"].previous == ("older", "newer")
    assert flows["combined"].t_out == pytest.approx((80 * 20 + 40 * 10) / 120)
    assert flows["last"].covered == pytest.approx(10 / 15)
    # До конца самой длинной ветви дошли 60 из 80 ранних, а не часть обеих партий.
    assert (flows["older"].length, flows["older"].retained) == (4, .75)
    assert (flows["newer"].length, flows["newer"].retained) == (3, .4)
    assert (flows["combined"].length, flows["combined"].retained) == (3, .5)


@pytest.mark.parametrize("delay,covered,length", [
    (0, 1, 2), (179, 1, 2), (180, 1, 1), (1440, 1, 1), (1441, 0, 1),
])
def test_window_endpoints_and_same_timestamp(delay, covered, length):
    flows = compute_flows(make_df([
        tx("b", delay, "b", "c", 100), tx("a", 0, "a", "b", 100),
    ]))
    assert flows["b"].covered == flows["a"].forwarded == covered
    assert flows["b"].t_out == flows["a"].t_next == (delay if covered else None)
    assert flows["a"].length == length


def test_self_transfers_and_expired_lots():
    df = make_df([
        tx("old", 0, "a", "b", 30),
        tx("self", 3, "b", "b", 10),
        tx("new", 10, "c", "b", 50),
        tx("next", 65, "b", "a", 80),
    ])
    flows = compute_flows(df, replace(DEFAULT_CONFIG, flow_hours=1, hot_hours=.5))
    assert flows["self"] == Flow()
    assert flows["old"].forwarded == 0
    assert flows["next"].previous == ("new",)
    assert flows["next"].covered == .625
    assert flows["new"].length == 1
    assert compute_flows(df.iloc[:0]) == {}


def test_long_chain_without_recursion():
    n = 1500
    df = make_df([tx(str(i), i, str(i), str(i + 1), n - i) for i in range(n)])
    flows = compute_flows(df)
    assert flows["0"].length == n
    assert flows["0"].retained == pytest.approx(1 / n)
    assert len(connected_ids(flows, "0")) == n
