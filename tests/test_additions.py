"""Границы поведенческих правил и защита от ложных срабатываний."""
from datetime import datetime, timedelta

import pytest

from core.graph import detect_communities
from core.load import DataValidationError, load_transactions
from core.score import analyze_transactions
from export import account_report_csv
from tests.conftest import make_df, make_tx, rows_to_csv_bytes


def tx(i, minute, amount, src="a", dst="b", age=100):
    timestamp = datetime(2026, 1, 1) + timedelta(minutes=minute)
    return make_tx(str(i), str(timestamp), src, dst, amount, age_days=age)


def check(rows, rule, expected):
    analysis = analyze_transactions(make_df(rows))
    hits = [f for f in analysis.findings if f.rule_id == rule]
    assert bool(hits) == expected
    if expected:
        assert set(hits[0].transaction_ids) == {r["transaction_id"] for r in rows}
    return analysis.transactions.risk_score


@pytest.mark.parametrize("amount,count,end,hit", [
    (49700, 6, 240, True), (99300, 5, 240, True), (47500, 3, 1440, True),
    (47499, 3, 24, False), (50000, 3, 24, False), (49900, 3, 1441, False),
    (49500, 1, 0, False), (49800, 2, 24, False),
])
def test_band(amount, count, end, hit):
    rows = [tx(i, 600 + (end if i == count - 1 else i), amount) for i in range(count)]
    assert (check(rows, "structuring", hit) >= 70).all() == hit


@pytest.mark.parametrize("start,count,end,total,hit", [
    (180, 4, 15, 120000, True), (180, 5, 15, 120000, True),
    (295, 4, 4, 100000, True), (295, 4, 5, 120000, False),
    (180, 3, 10, 120000, False), (180, 4, 31, 120000, False),
    (180, 4, 30, 99999, False), (180, 4, 30, 100000, True),
    (600, 10, 30, 2000000, False),
])
def test_nights(start, count, end, total, hit):
    rows = [tx(i, start + (end if i == count - 1 else i), total / count, dst=str(i))
            for i in range(count)]
    assert (check(rows, "night_burst", hit) >= 70).all() == hit


@pytest.mark.parametrize("income,amounts,end,hit", [
    (900000, [268000, 295000, 310000], 25, True),
    (100000, [40000, 45000], 60, True), (100000, [50000, 50000], 60, True),
    (100000, [40000, 45000], 61, False), (100000, [40000, 44900], 60, False),
    (100000, [50000, 50100], 60, False), (100000, [13000] * 7, 30, False),
    (1000000, [95000] * 10, 30, False), (100000, [90000, 5000], 30, False),
])
def test_split(income, amounts, end, hit):
    rows = [tx("in", 600, income)] + [
        tx(i, 600 + end - i, amount, "b", str(i)) for i, amount in enumerate(amounts)]
    scores = check(rows, "split_transit", hit)
    if hit:
        assert scores.min() >= 70
    if len(amounts) > 6:
        assert scores.max() < 70


@pytest.mark.parametrize("age,delay,out,hit", [
    (10, 360, 100000, True), (29, 1440, 90000, True), (30, 1440, 90000, False),
    (29, 1441, 90000, False), (29, 360, 89850, False),
])
def test_velocity(age, delay, out, hit):
    rows = [tx(1, 600, 150000), tx(2, 600 + delay, out, "b", "c", age)]
    assert (check(rows, "new_account_velocity", hit).max() >= 70) == hit


def test_young_alone():
    day, night = (check([tx(1, minute, 50000000, age=1)], "new_account_velocity", False).max()
                  for minute in (600, 180))
    assert 0 < day < night < 70


def test_communities():
    frame = make_df([tx(i, i, 100, *pair) for i, pair in enumerate(["ab", "bc", "de", "ef"])])
    frame["risk_score"] = 75
    result = detect_communities(frame)
    assert result == detect_communities(frame.sample(frac=1, random_state=3))
    assert [r["accounts"] for r in result] == [tuple("abc"), tuple("def")]
    assert all(r["count"] == 2 and r["total"] == 200 and r["max_score"] == 75 for r in result)


def test_chain_report():
    data = analyze_transactions(make_df([tx("<script>", 600, 150000), tx(2, 610, 140000, "b", "c")]))
    report = account_report_csv(data, "a", data.findings[0].transaction_ids)
    assert b"<script>" not in report and b"&lt;script&gt;" in report
    assert "Звено цепочки" in report.decode("utf-8-sig")


valid = tx(1, 600, 100)
bad_files = [b"", b"  ", b"wrong,header", b"bad\x00", b"\xff", b"x,x", rows_to_csv_bytes([valid, valid])]
bad_files.extend(rows_to_csv_bytes([{**valid, key: value}]) for key, value in [
    ("amount", 0), ("timestamp", "bad"), ("sender_account_age_days", -1),
    ("receiver_account", ""), ("transaction_id", ""),
])


@pytest.mark.parametrize("source", bad_files, ids=range(12))
def test_damaged_csv(source):
    with pytest.raises(DataValidationError):
        load_transactions(source)


def test_separator():
    with pytest.raises(DataValidationError, match=";"):
        load_transactions(rows_to_csv_bytes([valid]).replace(b",", b";"))
