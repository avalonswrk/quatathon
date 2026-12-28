"""Тесты риск-скора, причин и защиты от ложных срабатываний (core/score.py)."""

from __future__ import annotations

from datetime import datetime, timedelta

from core.config import (
    DEFAULT_CONFIG,
    RISK_LEVEL_HIGH,
    RISK_LEVEL_LOW,
    RISK_LEVEL_MEDIUM,
    RulesConfig,
)
from core.score import analyze_transactions, classify_risk_level
from tests.conftest import make_df, make_tx


def test_risk_levels() -> None:
    assert classify_risk_level(70) == RISK_LEVEL_HIGH
    assert classify_risk_level(100) == RISK_LEVEL_HIGH
    assert classify_risk_level(69) == RISK_LEVEL_MEDIUM
    assert classify_risk_level(40) == RISK_LEVEL_MEDIUM
    assert classify_risk_level(39) == RISK_LEVEL_LOW
    assert classify_risk_level(0) == RISK_LEVEL_LOW


def test_score_uses_one_base_even_with_multiple_main_rules() -> None:
    # Дробление, транзит и слабые признаки дают единственную базу 70.
    rows = [
        make_tx("H1", "2026-12-01 10:00:00", "S", "Z1", 10_000, age_days=5),
        make_tx("H2", "2026-12-02 10:00:00", "S", "Z2", 10_000, age_days=5),
        make_tx("H3", "2026-12-03 10:00:00", "S", "Z3", 10_000, age_days=5),
        make_tx("IN1", "2026-12-04 01:00:00", "S", "M1", 120_000, age_days=5),
        make_tx("IN2", "2026-12-04 01:05:00", "S", "M2", 120_000, age_days=5),
        make_tx("IN3", "2026-12-04 01:10:00", "S", "M3", 120_000, age_days=5),
        make_tx("OUT1", "2026-12-04 01:30:00", "M1", "R", 115_000, age_days=5),
        make_tx("OUT2", "2026-12-04 01:35:00", "M2", "R", 115_000, age_days=5),
        make_tx("OUT3", "2026-12-04 01:40:00", "M3", "R", 115_000, age_days=5),
    ]
    result = analyze_transactions(make_df(rows))
    in1 = result.transactions.loc[result.transactions["transaction_id"] == "IN1"].iloc[0]

    assert in1["main_rule_score"] == 70 and in1["main_rule"] == "Дробление и сборка"
    assert in1["helper_score"] == round(29 * in1["signal_z"])
    assert 70 < in1["risk_score"] == 70 + in1["helper_score"] <= 99
    assert in1["risk_level"] == RISK_LEVEL_HIGH
    assert 1 <= len(in1["reasons"]) <= 3
    forbidden_words = ("виновен", "мошенник", "преступник", "заблокировать")
    joined = " ".join(in1["reasons"]).lower()
    assert not any(word in joined for word in forbidden_words)

    acc_s = result.accounts.loc[result.accounts["account_id"] == "S"].iloc[0]
    assert acc_s["risk_score"] == result.transactions.loc[result.transactions.sender_account == "S", "risk_score"].max()
    assert 1 <= len(acc_s["reasons"]) <= 3


def test_helpers_alone_never_reach_high_risk() -> None:
    # Даже с завышенными весами вспомогательных правил без основного правила скор < 70.
    aggressive_cfg = RulesConfig(
        young_account_score=40,
        night_score=40,
        anomaly_score=40,
    )
    rows = [
        make_tx("N1", "2026-12-01 12:00:00", "U", "A", 10_000, age_days=2),
        make_tx("N2", "2026-12-02 12:00:00", "U", "A", 10_000, age_days=2),
        make_tx("N3", "2026-12-03 12:00:00", "U", "A", 10_000, age_days=2),
        # Ниже минимума нового основного правила, но всё ещё аномалия ×5.
        make_tx("BIG", "2026-12-04 02:00:00", "U", "A", 50_000, age_days=2),
    ]
    result = analyze_transactions(make_df(rows), config=aggressive_cfg)
    assert int(result.transactions["risk_score"].max()) <= 69
    assert all(lvl != RISK_LEVEL_HIGH for lvl in result.transactions["risk_level"])


def test_false_positive_salary_hub_is_low_risk() -> None:
    base = datetime(2026, 12, 10, 11, 0)
    rows = [
        make_tx(
            f"PAY_{i}",
            (base + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:%S"),
            "PAYROLL_CORP",
            f"EMP_{i}",
            250_000,
        )
        for i in range(20)
    ]
    result = analyze_transactions(make_df(rows), DEFAULT_CONFIG)
    assert int(result.transactions["risk_score"].max()) < 40
    assert int(result.accounts["risk_score"].max()) < 40


def test_false_positive_shop_is_low_risk() -> None:
    base = datetime(2026, 12, 10, 9, 0)
    rows = [
        make_tx(
            f"BUY_{i}",
            (base + timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S"),
            f"CUST_{i}",
            "COFFEE_SHOP",
            5_000,
        )
        for i in range(25)
    ]
    # Магазин оплачивает небольшую поставку (< 80%)
    rows.append(make_tx("SUP_1", "2026-12-11 15:00:00", "COFFEE_SHOP", "SUPPLIER", 15_000))

    result = analyze_transactions(make_df(rows), DEFAULT_CONFIG)
    assert int(result.transactions["risk_score"].max()) < 40
    shop_row = result.accounts.loc[result.accounts["account_id"] == "COFFEE_SHOP"].iloc[0]
    assert shop_row["risk_score"] < 40


def test_false_positive_single_large_transfer_below_70() -> None:
    rows = [
        make_tx(
            "HUGE",
            "2026-12-10 02:15:00",
            "NEW_CLIENT",
            "PROPERTY_SELLER",
            50_000_000,
            age_days=5,
        )
    ]
    result = analyze_transactions(make_df(rows), DEFAULT_CONFIG)
    score = int(result.transactions.loc[0, "risk_score"])
    assert score == 19  # Размер, новая пара и слабый контекст без основного правила
    assert score < 70


def test_collect_withdraw_does_not_transfer_collector_risk_to_payers() -> None:
    rows = [
        make_tx(f"in-{i}", f"2026-12-01 10:0{i}:00", f"payer-{i}", "collector",
                10_000, age_days=5 if i == 0 else 180)
        for i in range(8)
    ]
    rows.append(make_tx("out", "2026-12-01 12:00:00", "collector", "dest", 70_000))
    result = analyze_transactions(make_df(rows))
    accounts = result.accounts.set_index("account_id")
    tx = result.transactions.set_index("transaction_id")

    assert tx.at["in-0", "risk_score"] > tx.at["in-1", "risk_score"]
    assert tx.risk_score.ge(70).all()
    assert accounts.at["collector", "risk_level"] == RISK_LEVEL_HIGH
    assert accounts.at["collector", "flagged_tx_count"] == 9
    assert accounts.at["payer-0", "risk_score"] == round(69 * tx.at["in-0", "signal_z"])
    assert accounts.at["payer-0", "triggered_rules"] == ["Молодой счёт"]
    assert accounts.at["payer-1", "risk_score"] == round(69 * tx.at["in-1", "signal_z"])
    assert accounts.at["payer-1", "reasons"] == []
    for i in range(8):
        payer = accounts.loc[f"payer-{i}"]
        assert payer.flagged_tx_count == 0
        assert payer.main_rule == ""
        assert payer.out_count == 1 and payer.total_out == 10_000


def test_payer_keeps_independent_transit_on_same_payment() -> None:
    rows = [
        make_tx("start", "2026-12-01 09:55:00", "source", "intermediary", 120_000),
        make_tx("payment", "2026-12-01 10:00:00", "intermediary", "collector",
                110_000, age_days=5),
        *(make_tx(f"in-{i}", f"2026-12-01 10:0{i}:00", f"payer-{i}", "collector", 10_000)
          for i in range(1, 8)),
        make_tx("out", "2026-12-01 12:00:00", "collector", "dest", 160_000),
    ]
    result = analyze_transactions(make_df(rows))
    payer = result.accounts.set_index("account_id").loc["intermediary"]
    assert payer.risk_score == 86 and payer.flagged_tx_count == 2
    assert payer.triggered_rules == ["Транзит", "Быстрый оборот нового счёта", "Молодой счёт"]
    assert "Сбор и вывод" not in payer.reasons_text


def test_no_hardcoded_account_ids_invariance() -> None:
    rows_a = [
        make_tx("T1", "2026-12-01 10:00:00", "KZ001", "KZ002", 200_000),
        make_tx("T2", "2026-12-01 10:20:00", "KZ002", "KZ003", 190_000),
    ]
    rows_b = [
        make_tx("T1", "2026-12-01 10:00:00", "ACC_ALPHA", "ACC_BETA", 200_000),
        make_tx("T2", "2026-12-01 10:20:00", "ACC_BETA", "ACC_GAMMA", 190_000),
    ]
    res_a = analyze_transactions(make_df(rows_a))
    res_b = analyze_transactions(make_df(rows_b))
    assert list(res_a.transactions["risk_score"]) == list(res_b.transactions["risk_score"])
    assert list(res_a.transactions["main_rule"]) == list(res_b.transactions["main_rule"])


def test_empty_dataframe_returns_empty_result() -> None:
    res = analyze_transactions(make_df([]))
    assert res.transactions.empty
    assert res.accounts.empty
    assert res.findings == []


def test_account_sorting_prioritizes_primary_actor_on_tie() -> None:
    rows = [
        make_tx("T1", "2026-12-01 10:00:00", "ORIGIN", "MULE", 200_000),
        make_tx("T2", "2026-12-01 10:20:00", "MULE", "DEST", 190_000),
    ]
    res = analyze_transactions(make_df(rows))
    assert res.accounts.iloc[0]["account_id"] == "MULE"
    assert res.accounts.iloc[0]["risk_score"] == 81
    assert res.accounts.iloc[0]["primary_main_hits"] == 1
