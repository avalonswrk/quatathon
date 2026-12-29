"""Тесты всех основных и вспомогательных правил (core/rules.py)."""

from __future__ import annotations

from datetime import datetime, timedelta

from core.config import (
    DEFAULT_CONFIG,
    RULE_AMOUNT_ANOMALY,
    RULE_COLLECT_WITHDRAW,
    RULE_CYCLE,
    RULE_NIGHT_TIME,
    RULE_SPLIT_COLLECT,
    RULE_TRANSIT,
    RULE_YOUNG_ACCOUNT,
)
from core.rules import (
    _build_records,
    detect_amount_anomalies,
    detect_collect_withdraw,
    detect_cycles,
    detect_night_transactions,
    detect_split_collect,
    detect_transit,
    detect_young_accounts,
)
from tests.conftest import make_df, make_tx


# --- Транзит ---


def test_transit_detects_both_operations() -> None:
    df = make_df(
        [
            make_tx("T_IN", "2026-12-01 10:00:00", "A", "M", 150_000),
            make_tx("T_OUT", "2026-12-01 10:35:00", "M", "B", 140_000),
        ]
    )
    findings = detect_transit(_build_records(df), DEFAULT_CONFIG)
    assert len(findings) == 1
    f = findings[0]
    assert f.rule_id == RULE_TRANSIT
    assert f.score == 75
    assert set(f.transaction_ids) == {"T_IN", "T_OUT"}
    assert f.primary_accounts == ("M",)
    assert "150 000" in f.reason and "140 000" in f.reason and "M" in f.reason


def test_transit_exact_boundaries_match() -> None:
    df = make_df(
        [
            make_tx("T1_IN", "2026-12-01 10:00:00", "A", "M1", 100_000),
            make_tx("T1_OUT", "2026-12-01 11:00:00", "M1", "B", 85_000),
            make_tx("T2_IN", "2026-12-01 12:00:00", "C", "M2", 100_000),
            make_tx("T2_OUT", "2026-12-01 12:00:00", "M2", "D", 100_000),
        ]
    )
    findings = detect_transit(_build_records(df), DEFAULT_CONFIG)
    assert len(findings) == 2


def test_transit_negative_cases() -> None:
    df = make_df(
        [
            # Сумма < 100 000
            make_tx("LOW_IN", "2026-12-01 09:00:00", "A", "M1", 99_999),
            make_tx("LOW_OUT", "2026-12-01 09:10:00", "M1", "B", 95_000),
            # Доля < 85%
            make_tx("R1_IN", "2026-12-01 10:00:00", "A", "M2", 100_000),
            make_tx("R1_OUT", "2026-12-01 10:10:00", "M2", "B", 84_999),
            # Доля > 100%
            make_tx("R2_IN", "2026-12-01 11:00:00", "A", "M3", 100_000),
            make_tx("R2_OUT", "2026-12-01 11:10:00", "M3", "B", 100_500),
            # Прошло 61 мин
            make_tx("LATE_IN", "2026-12-01 12:00:00", "A", "M4", 100_000),
            make_tx("LATE_OUT", "2026-12-01 13:01:00", "M4", "B", 95_000),
            # Возврат тому же отправителю (не транзит дальше, а круг)
            make_tx("BACK_IN", "2026-12-01 14:00:00", "X", "M5", 100_000),
            make_tx("BACK_OUT", "2026-12-01 14:15:00", "M5", "X", 95_000),
        ]
    )
    assert detect_transit(_build_records(df), DEFAULT_CONFIG) == []


# --- Круг ---


def test_cycle_2_3_and_5_hops_detected() -> None:
    df = make_df(
        [
            # 2 шага
            make_tx("C2_1", "2026-12-01 08:00:00", "A", "B", 50_000),
            make_tx("C2_2", "2026-12-01 10:00:00", "B", "A", 50_000),
            # 3 шага
            make_tx("C3_1", "2026-12-03 08:00:00", "C", "D", 80_000),
            make_tx("C3_2", "2026-12-03 18:00:00", "D", "E", 75_000),
            make_tx("C3_3", "2026-12-04 08:00:00", "E", "C", 70_000),
            # 5 шагов ровно за 48 часов
            make_tx("C5_1", "2026-12-06 10:00:00", "P1", "P2", 60_000),
            make_tx("C5_2", "2026-12-06 20:00:00", "P2", "P3", 60_000),
            make_tx("C5_3", "2026-12-07 06:00:00", "P3", "P4", 60_000),
            make_tx("C5_4", "2026-12-07 20:00:00", "P4", "P5", 60_000),
            make_tx("C5_5", "2026-12-08 10:00:00", "P5", "P1", 60_000),
        ]
    )
    findings = detect_cycles(_build_records(df), DEFAULT_CONFIG)
    tx_sets = {frozenset(f.transaction_ids) for f in findings}
    assert frozenset({"C2_1", "C2_2"}) in tx_sets
    assert frozenset({"C3_1", "C3_2", "C3_3"}) in tx_sets
    assert frozenset({"C5_1", "C5_2", "C5_3", "C5_4", "C5_5"}) in tx_sets
    assert all(f.rule_id == RULE_CYCLE and f.score == 75 for f in findings)


def test_cycle_negative_cases() -> None:
    df = make_df(
        [
            # 6 шагов (слишком длинный)
            make_tx("L6_1", "2026-12-01 10:00:00", "A1", "A2", 60_000),
            make_tx("L6_2", "2026-12-01 11:00:00", "A2", "A3", 60_000),
            make_tx("L6_3", "2026-12-01 12:00:00", "A3", "A4", 60_000),
            make_tx("L6_4", "2026-12-01 13:00:00", "A4", "A5", 60_000),
            make_tx("L6_5", "2026-12-01 14:00:00", "A5", "A6", 60_000),
            make_tx("L6_6", "2026-12-01 15:00:00", "A6", "A1", 60_000),
            # 48 ч + 1 мин
            make_tx("TM_1", "2026-12-05 10:00:00", "B1", "B2", 60_000),
            make_tx("TM_2", "2026-12-07 10:01:00", "B2", "B1", 60_000),
            # Нарушен порядок времени
            make_tx("ORD_1", "2026-12-10 10:00:00", "C1", "C2", 60_000),
            make_tx("ORD_2", "2026-12-10 12:00:00", "C3", "C1", 60_000),
            make_tx("ORD_3", "2026-12-10 14:00:00", "C2", "C3", 60_000),
            # Одно звено < 50 000
            make_tx("SM_1", "2026-12-12 10:00:00", "D1", "D2", 60_000),
            make_tx("SM_2", "2026-12-12 11:00:00", "D2", "D1", 49_999),
        ]
    )
    assert detect_cycles(_build_records(df), DEFAULT_CONFIG) == []


def test_cycle_same_timestamp_deduplicated() -> None:
    df = make_df(
        [
            make_tx("SAME_1", "2026-12-01 10:00:00", "A", "B", 70_000),
            make_tx("SAME_2", "2026-12-01 10:00:00", "B", "A", 70_000),
        ]
    )
    findings = detect_cycles(_build_records(df), DEFAULT_CONFIG)
    assert len(findings) == 1


# --- Дробление и сборка ---


def test_split_collect_detects_three_and_four_intermediaries() -> None:
    df = make_df(
        [
            make_tx("SC_IN1", "2026-12-01 10:00:00", "S", "M1", 100_000),
            make_tx("SC_IN2", "2026-12-01 10:10:00", "S", "M2", 100_000),
            make_tx("SC_IN3", "2026-12-01 10:20:00", "S", "M3", 100_000),
            make_tx("SC_IN4", "2026-12-01 10:30:00", "S", "M4", 100_000),
            make_tx("SC_OUT1", "2026-12-01 11:00:00", "M1", "R", 98_000),
            make_tx("SC_OUT2", "2026-12-01 11:15:00", "M2", "R", 97_000),
            make_tx("SC_OUT3", "2026-12-01 11:30:00", "M3", "R", 99_000),
            make_tx("SC_OUT4", "2026-12-01 11:55:00", "M4", "R", 96_000),
        ]
    )
    findings = detect_split_collect(_build_records(df), DEFAULT_CONFIG)
    assert len(findings) == 1
    f = findings[0]
    assert f.rule_id == RULE_SPLIT_COLLECT
    assert f.score == 80
    assert len(f.transaction_ids) == 8
    assert f.primary_accounts == ("S", "R")
    assert "4 посредников" in f.reason


def test_split_collect_negative_cases() -> None:
    df = make_df(
        [
            # Только 2 посредника
            make_tx("TWO_IN1", "2026-12-01 10:00:00", "S1", "M1", 50_000),
            make_tx("TWO_IN2", "2026-12-01 10:10:00", "S1", "M2", 50_000),
            make_tx("TWO_OUT1", "2026-12-01 10:30:00", "M1", "R1", 49_000),
            make_tx("TWO_OUT2", "2026-12-01 10:40:00", "M2", "R1", 49_000),
            # Выход за окно 2 часа
            make_tx("SLOW_IN1", "2026-12-02 10:00:00", "S2", "K1", 50_000),
            make_tx("SLOW_IN2", "2026-12-02 10:10:00", "S2", "K2", 50_000),
            make_tx("SLOW_IN3", "2026-12-02 10:20:00", "S2", "K3", 50_000),
            make_tx("SLOW_OUT1", "2026-12-02 11:00:00", "K1", "R2", 50_000),
            make_tx("SLOW_OUT2", "2026-12-02 11:30:00", "K2", "R2", 50_000),
            make_tx("SLOW_OUT3", "2026-12-02 12:05:00", "K3", "R2", 50_000),
            # Сотрудники получили зарплату и купили кофе в одном магазине
            make_tx("SAL_1", "2026-12-03 10:00:00", "CORP", "E1", 200_000),
            make_tx("SAL_2", "2026-12-03 10:05:00", "CORP", "E2", 200_000),
            make_tx("SAL_3", "2026-12-03 10:10:00", "CORP", "E3", 200_000),
            make_tx("COF_1", "2026-12-03 10:30:00", "E1", "CAFE", 2_000),
            make_tx("COF_2", "2026-12-03 10:35:00", "E2", "CAFE", 2_500),
            make_tx("COF_3", "2026-12-03 10:40:00", "E3", "CAFE", 1_800),
        ]
    )
    assert detect_split_collect(_build_records(df), DEFAULT_CONFIG) == []


# --- Сбор и вывод ---


def test_collect_withdraw_detects_maximal_burst() -> None:
    base = datetime(2026, 12, 1, 9, 0)
    rows = [
        make_tx(
            f"IN_{i}",
            (base + timedelta(hours=i * 4)).strftime("%Y-%m-%d %H:%M:%S"),
            f"SRC_{i}",
            "COL",
            100_000,
        )
        for i in range(9)
    ]
    rows.append(
        make_tx(
            "OUT_1",
            (base + timedelta(hours=9 * 4 + 2)).strftime("%Y-%m-%d %H:%M:%S"),
            "COL",
            "DEST",
            800_000,
        )
    )
    findings = detect_collect_withdraw(_build_records(make_df(rows)), DEFAULT_CONFIG)
    assert len(findings) == 1
    f = findings[0]
    assert f.rule_id == RULE_COLLECT_WITHDRAW
    assert f.score == 70
    assert f.primary_accounts == ("COL",)
    assert f.metadata["sender_count"] == 9
    assert len(f.transaction_ids) == 10


def test_collect_withdraw_negative_cases() -> None:
    base = datetime(2026, 12, 1, 9, 0)
    # 7 уникальных отправителей (8 операций, но один отправитель повторился)
    rows_7 = [
        make_tx(
            f"S7_{i}",
            (base + timedelta(hours=i * 2)).strftime("%Y-%m-%d %H:%M:%S"),
            f"SRC_{i % 7}",
            "C1",
            50_000,
        )
        for i in range(8)
    ]
    rows_7.append(make_tx("S7_OUT", "2026-12-02 08:00:00", "C1", "X", 390_000))

    # 8 уникальных отправителей, но выведено только 79%
    rows_low_out = [
        make_tx(
            f"L_{i}",
            (base + timedelta(hours=i * 2)).strftime("%Y-%m-%d %H:%M:%S"),
            f"U_{i}",
            "C2",
            100_000,
        )
        for i in range(8)
    ]
    rows_low_out.append(make_tx("L_OUT", "2026-12-02 10:00:00", "C2", "X", 632_000))

    # Вывод через 24 ч 1 мин
    rows_late = [
        make_tx(
            f"T_{i}",
            (base + timedelta(hours=i * 2)).strftime("%Y-%m-%d %H:%M:%S"),
            f"V_{i}",
            "C3",
            100_000,
        )
        for i in range(8)
    ]
    last_in = base + timedelta(hours=7 * 2)
    rows_late.append(
        make_tx(
            "T_OUT",
            (last_in + timedelta(hours=24, minutes=1)).strftime("%Y-%m-%d %H:%M:%S"),
            "C3",
            "X",
            750_000,
        )
    )

    df = make_df(rows_7 + rows_low_out + rows_late)
    (only,) = detect_collect_withdraw(_build_records(df), DEFAULT_CONFIG)
    assert only.rule_id == "near_collect_withdraw" and only.is_near
    assert set(only.transaction_ids) == {row["transaction_id"] for row in rows_7}


# --- Вспомогательные правила ---


def test_helper_young_account_and_night_boundaries() -> None:
    df = make_df(
        [
            make_tx("Y_ON", "2026-12-01 00:00:00", "A", "B", 1000, age_days=29),
            make_tx("N_EDGE", "2026-12-01 04:59:59", "A", "B", 1000, age_days=30),
            make_tx("DAY_1", "2026-12-01 05:00:00", "A", "B", 1000, age_days=30),
            make_tx("DAY_2", "2026-12-01 23:59:59", "A", "B", 1000, age_days=100),
        ]
    )
    records = _build_records(df)
    young = detect_young_accounts(records, DEFAULT_CONFIG)
    night = detect_night_transactions(records, DEFAULT_CONFIG)

    assert [f.transaction_ids[0] for f in young] == ["Y_ON"]
    assert young[0].rule_id == RULE_YOUNG_ACCOUNT and young[0].score == 10
    assert [f.transaction_ids[0] for f in night] == ["Y_ON", "N_EDGE"]
    assert all(f.rule_id == RULE_NIGHT_TIME and f.score == 10 for f in night)


def test_helper_amount_anomaly_leave_one_out() -> None:
    df = make_df(
        [
            make_tx("H1", "2026-12-01 10:00:00", "U", "X", 10_000),
            make_tx("H2", "2026-12-02 10:00:00", "U", "X", 10_000),
            make_tx("H3", "2026-12-03 10:00:00", "U", "X", 10_000),
            make_tx("SPIKE", "2026-12-04 10:00:00", "U", "X", 50_000),
            # Недостаточно истории (всего 3 операции => 2 других < 3)
            make_tx("S1", "2026-12-01 10:00:00", "NEWU", "Y", 1_000),
            make_tx("S2", "2026-12-02 10:00:00", "NEWU", "Y", 1_000),
            make_tx("S3", "2026-12-03 10:00:00", "NEWU", "Y", 100_000),
        ]
    )
    findings = detect_amount_anomalies(_build_records(df), DEFAULT_CONFIG)
    assert [f.transaction_ids[0] for f in findings] == ["SPIKE"]
    assert findings[0].rule_id == RULE_AMOUNT_ANOMALY
    assert findings[0].score == 15
