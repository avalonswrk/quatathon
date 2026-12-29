"""Границы трёх диапазонов, защита истории и объяснения в обоих отчётах."""
from dataclasses import replace

import pandas as pd
import pytest

from core.config import DEFAULT_CONFIG, NEAR_RULES
from core.score import analyze_transactions, reclassify
from export import account_report_csv, review_csv
from tests.conftest import make_df, make_tx


def transfer(i, sender, receiver, amount, minute=0, **kwargs):
    stamp = pd.Timestamp("2026-02-01 12:00") + pd.Timedelta(minutes=minute)
    return make_tx(str(i), str(stamp), sender, receiver, amount, **kwargs)


def test_new_account_velocity_alone_stays_below_70():
    for minutes, high in [(90, False), (30, True)]:
        result = analyze_transactions(make_df([
            transfer(1, "a", "b", 110000), transfer(2, "b", "c", 105000, minutes, age_days=2)
        ]))
        assert any(f.rule_id == "new_account_velocity" for f in result.findings)
        for row in result.transactions.itertuples():
            assert row.risk_score == (70 + round(29 * row.signal_z) if high else round(69 * row.signal_z))


def test_night_burst_stays_70_plus():
    result = analyze_transactions(make_df([
        transfer(i, "a", str(i), 25000, -600 + i) for i in range(4)
    ]))
    assert result.transactions.main_rule.eq("Ночная серия").all()
    assert result.transactions.risk_score.ge(70).all()


@pytest.mark.parametrize("pause", [60, 60.5, 61, 75, 75.1, 76])
def test_near_miss_transit_61_to_75_min(pause):
    result = analyze_transactions(make_df([
        transfer(1, "a", "b", 100000), transfer(2, "b", "c", 95000, pause)
    ]))
    for row in result.transactions.itertuples():
        if 61 <= pause <= 75:
            assert row.risk_score == 45 + round(24 * row.signal_z)
            assert f"пауза {pause} мин" in row.reasons_text and "порог 60" in row.reasons_text
        else:
            assert row.main_rule_score == (70 if pause == 60 else 0)


@pytest.mark.parametrize("n", [5, 6, 7, 8])
def test_near_miss_collect_withdraw_6_7_senders(n):
    rows = [transfer(i, str(i), "pool", 10000, i) for i in range(n)]
    rows.append(transfer("out", "pool", "dst", n * 8000, 10))
    result = analyze_transactions(make_df(rows))
    base = 0 if n == 5 else 70 if n == 8 else 45
    assert result.transactions.main_rule_score.eq(base).all()
    accounts = result.accounts.set_index("account_id")
    assert accounts.loc["pool"].main_rule_score == base
    if base == 45:
        assert f"{n} отправителей (порог 8)" in accounts.loc["pool"].reasons_text
    for i in range(n):
        payer = accounts.loc[str(i)]
        assert payer.main_rule_score == 0 and payer.risk_score < 40
        assert "сбор" not in payer.reasons_text.lower()


@pytest.mark.parametrize("n", [6, 7, 8, 9, 10, 11, 12])
def test_near_miss_split_transit_7_to_8_parts(n):
    rows = [transfer("in", "a", "b", n * 20000)]
    rows += [transfer(i, "b", str(i), 18000, i + 1) for i in range(n)]
    result = analyze_transactions(make_df(rows))
    assert result.transactions.main_rule_score.eq(70 if n == 6 else 45 if n in (7, 8) else 0).all()
    if n in (7, 8):
        assert result.transactions.reasons_text.str.contains(f"{n} частей").all()
    if n >= 10:
        assert not any(f.rule_id in NEAR_RULES for f in result.findings)


def test_score_40_plus_always_has_nonempty_reason():
    df = make_df([transfer(i, str(i), str(i + 1), 5_000_000 * 1.01**i, i) for i in range(6)])
    result = analyze_transactions(df)
    assert not result.findings
    for table in (result.transactions, result.accounts):
        elevated = table[table.risk_score >= 40]
        assert not elevated.empty and elevated.triggered_rules.map(bool).all()
        assert elevated.reasons_text.str.contains("Повышенные сигналы без правила").all()
    account = result.accounts.iloc[0].account_id
    for data in (account_report_csv(result, account), review_csv(result, {account})):
        assert "Повышенные сигналы" in data.decode("utf-8-sig")


def test_self_transfer_does_not_pollute_signals():
    rows = [transfer(i, "a", "b", 10000 + i, i) for i in range(5)]
    extra = transfer("self", "a", "a", 10000000, 2.5, city="Астана")
    with_self = analyze_transactions(make_df(rows + [extra])).signals
    for tid, s in analyze_transactions(make_df(rows)).signals.items():
        assert with_self[tid].values == s.values and with_self[tid].observations == s.observations
    assert analyze_transactions(make_df([extra])).signals["self"].values["Всплеск"] == 0


def test_new_recipient_requires_3_prior_tx():
    rows = [transfer(i, "a", str(i), 100000, i) for i in range(4)]
    signals = analyze_transactions(make_df(rows)).signals
    assert [signals[str(i)].values["Новый получатель"] > 0 for i in range(4)] == [False]*3 + [True]


def test_threshold_changes_levels_only():
    df = make_df([transfer(1, "a", "b", 100000), transfer(2, "b", "c", 95000, 61)])
    default = analyze_transactions(df)
    lower = reclassify(default, replace(DEFAULT_CONFIG, high_risk_threshold=45))
    for a, b in ((default.transactions, lower.transactions), (default.accounts, lower.accounts)):
        assert a.risk_score.tolist() == b.risk_score.tolist()
        assert a.risk_level.eq("средний").all() and b.risk_level.eq("высокий").all()


def test_reclassify_preserves_payer_count():
    rows = [transfer(i, str(i), "pool", 10000, i) for i in range(7)]
    rows.append(transfer("out", "pool", "dst", 63000, 10))
    base = analyze_transactions(make_df(rows))
    lowered = reclassify(base, replace(DEFAULT_CONFIG, high_risk_threshold=45))
    counts = lowered.accounts.set_index("account_id").flagged_tx_count
    assert counts["pool"] == 8 and counts["dst"] == 1
    assert not counts.drop(["pool", "dst"]).any()


def test_near_miss_never_overrides_transit_on_shared_leg():
    rows = [transfer("in", "a", "b", 150000), transfer("mid", "b", "c", 140000, 61),
            transfer("out", "c", "d", 130000, 71)]
    result = analyze_transactions(make_df(rows))
    scores = result.transactions.set_index("transaction_id")
    assert scores.loc["in"].main_rule_score == 45
    assert scores.loc["mid"].main_rule_score == 70
    assert "Почти" not in scores.loc["mid"].reasons_text
    assert all("mid" not in f.transaction_ids for f in result.findings if f.is_near)


def test_new_account_multi_recipient_is_medium_45_to_69():
    result = analyze_transactions(make_df([
        transfer("in", "source", "young", 150000),
        transfer("first", "young", "x", 45000, 10, age_days=12),
        transfer("last", "young", "y", 45000, 1440, age_days=12),
    ]))
    for row in result.transactions.itertuples():
        assert row.risk_score == 45 + round(24 * row.signal_z)
        assert "на 2 разных счёта" in row.reasons_text


@pytest.mark.parametrize("cycle", [False, True])
def test_new_account_to_cycle_or_turnover_is_medium_45_to_69(cycle):
    rows = [transfer("in", "source", "young", 150000),
            transfer("out", "young", "next", 90000, 12, age_days=12)]
    if cycle:
        rows += [transfer("a", "next", "other", 52000, 2000),
                 transfer("b", "other", "next", 52000, 2010)]
    else:
        rows += [transfer("a", "next", "other", 54000, 1452)]
    tx = analyze_transactions(make_df(rows)).transactions.set_index("transaction_id")
    assert tx.loc[["in", "out"]].risk_score.between(45, 69).all()
    assert ("участвующий" if cycle else "переславший") in tx.loc["out"].reasons_text
    if cycle:
        assert tx.loc[["a", "b"]].risk_score.ge(70).all()


@pytest.mark.parametrize("extra", [[], [("next", 90000, 13)], [("x", 54000, 1453)],
                                   [("young", 10000, 13), ("x", 45000, 14)], [("x", 54000, 12)]])
def test_new_account_single_passive_recipient_uses_regular_formula(extra):
    rows = [transfer("in", "source", "young", 150000),
            transfer("out", "young", "next", 90000, 12, age_days=12)]
    rows.extend(transfer(i, "next", dst, value, time) for i, (dst, value, time) in enumerate(extra))
    tx = analyze_transactions(make_df(rows)).transactions.set_index("transaction_id")
    for row in tx.loc[["in", "out"]].itertuples():
        assert row.risk_score == round(69 * row.signal_z)


def test_new_account_same_recipient_twice_and_stronger_split():
    rows = [transfer("in", "a", "young", 150000),
            transfer("out", "young", "other", 50000, 1, age_days=10)]
    duplicate = analyze_transactions(make_df(rows + [
        transfer("again", "young", "other", 45000, 2, age_days=10)]))
    assert duplicate.transactions.main_rule_score.eq(0).all()
    strong = analyze_transactions(make_df(rows + [
        transfer("last", "young", "another", 90000, 2, age_days=10)]))
    assert strong.transactions.main_rule_score.eq(70).all()
    assert not any(f.is_near for f in strong.findings)
