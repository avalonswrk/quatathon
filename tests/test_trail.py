"""Контрольные маршруты и границы поиска по времени и сумме."""

from codecs import BOM_UTF8
from io import BytesIO

import pandas as pd
import pytest

from core.load import load_transactions
from core.score import analyze_transactions
from core.trail import BACKWARD, FORWARD, build_trail
from export import DEMO_FILE, RESULTS_FILE, results_csv
from tests.conftest import make_df, make_tx


@pytest.fixture(scope="module")
def demo():
    return analyze_transactions(load_transactions(DEMO_FILE).df).transactions


def tx(name, minute, source, target, amount):
    time = pd.Timestamp("2026-01-01") + pd.Timedelta(minutes=minute)
    return make_tx(name, str(time), source, target, amount)


def ids(trail):
    return [r.transaction_id for r in trail.rows]


def test_demo_split_and_recombination(demo):
    trail = build_trail(demo, "T000803", FORWARD)
    assert ids(trail) == ["T000803", "T000804", "T000805", "T000806",
                          "T000809", "T000810", "T000808"]
    assert [r.step for r in trail.rows] == [0, 1, 1, 1, 2, 2, 2]
    assert (trail.entered, trail.forwarded, trail.reached) == (900000, 873000, 846900)
    assert trail.rows[1].pause_minutes == pytest.approx(10 + 28 / 60)
    assert trail.rows[1].share == pytest.approx(268000 / 900000)
    assert trail.rows[4].parent_id == "T000804"
    assert trail.rows[1].risk_score == demo.set_index("transaction_id").at["T000804", "risk_score"]
    assert trail.rows[1].rule == "Дробление и сборка"
    assert not trail.truncated


def test_demo_forward_and_depth(demo):
    trail = build_trail(demo, "T000552", FORWARD)
    assert ids(trail) == ["T000552", "T000554", "T000555", "T000556", "T000558"]
    assert (trail.entered, trail.reached) == (683000, 570300)
    short = build_trail(demo, "T000552", FORWARD, depth=2)
    assert ids(short) == ids(trail)[:3]
    assert short.reached == 628600


def test_demo_backward_includes_whole_receipts(demo):
    trail = build_trail(demo, "T000810", BACKWARD)
    assert ids(trail) == ["T000810", "T000805", "T000803"]
    assert [r.step for r in trail.rows] == [0, -1, -2]
    assert (trail.entered, trail.reached) == (900000, 286200)
    assert trail.csv().startswith(BOM_UTF8)
    frame = pd.read_csv(BytesIO(trail.csv()))
    assert frame.transaction_id.tolist() == ids(trail)[::-1]
    assert frame["Время"].is_monotonic_increasing
    assert frame.shape == (3, 12)


@pytest.mark.parametrize("start", ["T000097", "T000277"])
def test_demo_no_continuation(demo, start):
    trail = build_trail(demo, start, FORWARD)
    assert ids(trail) == [start]
    assert trail.forwarded == 0
    assert trail.entered == trail.reached


def test_cycle_and_self_transfer():
    df = make_df([
        tx("start", 0, "a", "b", 100),
        tx("self", 1, "b", "b", 100),
        tx("next", 2, "b", "c", 95),
        tx("return", 3, "c", "a", 90),
    ])
    assert ids(build_trail(df, "start")) == ["start", "next", "return"]
    assert not build_trail(df, "self").rows


def test_partial_branches_and_unique_shared_operation():
    df = make_df([
        tx("in", 0, "a", "b", 110),
        tx("start", 1, "b", "c", 100),
        tx("first", 2, "c", "d", 50),
        tx("second", 3, "c", "d", 40),
        tx("shared", 4, "d", "e", 35),
    ])
    trail = build_trail(df.sample(frac=1, random_state=42), "start")
    assert ids(trail).count("shared") == 1
    assert (trail.entered, trail.forwarded, trail.reached) == (110, 90, 75)


def test_inclusive_window_and_minimum_share_with_strict_order():
    df = make_df([
        tx("start", 0, "a", "b", 100),
        tx("same", 0, "b", "c", 100),
        tx("tiny", 1, "b", "c", 4.99),
        tx("ok", 2, "b", "c", 5),
        tx("too_much", 3, "b", "c", 96),
        tx("last", 60, "b", "c", 90),
        tx("late", 61, "b", "c", 5),
    ])
    assert ids(build_trail(df, "start")) == ["start", "ok", "last"]
    assert ids(build_trail(df, "start", window_minutes=1440))[-1] == "late"


def test_nearest_receipts_first_until_covered():
    df = make_df([
        tx("early", 1, "x", "b", 100),
        tx("enough", 2, "y", "b", 85),
        tx("near", 3, "z", "b", 20),
        tx("same", 4, "w", "b", 20),
        tx("start", 4, "b", "a", 100),
    ])
    trail = build_trail(df, "start", BACKWARD)
    assert ids(trail) == ["start", "near", "enough"]
    assert trail.entered == 105


def test_limit_and_truncation_with_thirty_recipients():
    df = make_df([tx("start", 0, "a", "b", 100)] + [
        tx(f"pay{i}", i + 1, "b", str(i), 5) for i in range(30)
    ])
    trail = build_trail(df, "start", FORWARD)
    assert len(trail.rows) == 21 and not trail.truncated
    assert trail.forwarded == 100
    assert build_trail(df, "start", max_rows=10).truncated
    # 20 ветвей продолжаются ещё на два шага, предел 50 включая старт.
    extra = make_df([
        tx(f"leg{j}-{i}", 40 + j, str(i + 20*j), str(i + 20*(j+1)), 5)
        for j in range(2) for i in range(20)
    ])
    capped = build_trail(pd.concat([df, extra]), "start", max_rows=100)
    assert len(capped.rows) == len(set(ids(capped))) == 50
    assert capped.truncated


def test_csv_formula_and_decimal_amounts():
    df = make_df([
        tx("=1+2", 0, "a", "b", .3),
        tx("first", 1, "b", "c", .1),
        tx("last", 2, "b", "@recipient", .2),
    ])
    trail = build_trail(df, "=1+2")
    assert len(trail.rows) == 3
    assert b"'=1+2" in trail.csv() and b"'@recipient" in trail.csv()


def test_viewing_trails_does_not_modify_scores_or_results(demo):
    before = RESULTS_FILE.read_bytes()
    original = results_csv(demo)
    build_trail(demo, "T000803").csv()
    assert results_csv(demo) == original
    assert RESULTS_FILE.read_bytes() == before
