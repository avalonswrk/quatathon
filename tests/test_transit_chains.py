"""Склейка транзита по общим операциям без повторного начисления баллов."""

from core.config import DEFAULT_CONFIG, RULE_TRANSIT
from core.rules import _build_records, detect_transit
from core.score import analyze_transactions
from tests.conftest import make_df, make_tx


def test_overlapping_pairs_form_one_chain_with_per_hop_windows() -> None:
    # Весь путь дольше часа, но каждое следующее звено укладывается в час.
    df = make_df([
        make_tx("last", "2026-12-01 11:40", "C", "D", 130_000),
        make_tx("first", "2026-12-01 10:00", "A", "B", 150_000),
        make_tx("shared", "2026-12-01 10:50", "B", "C", 140_000),
    ])
    result = analyze_transactions(df)
    (finding,) = [f for f in result.findings if f.rule_id == RULE_TRANSIT]
    assert finding.transaction_ids == ("first", "shared", "last")
    assert finding.primary_accounts == ("B", "C")
    assert finding.involved_accounts == ("A", "B", "C", "D")
    assert finding.metadata["chain_accounts"] == ["A", "B", "C", "D"]
    assert "A → B → C → D" in finding.reason
    assert "150 000 → 140 000 → 130 000" in finding.reason
    assert "10:00" in finding.reason and "11:40" in finding.reason
    assert result.transactions["risk_score"].tolist() == [DEFAULT_CONFIG.transit_score] * 3
    assert result.transactions["reasons"].tolist() == [[finding.reason]] * 3


def test_same_time_chain_follows_links_even_if_ids_sort_backwards() -> None:
    records = _build_records(make_df([
        make_tx("z", "2026-12-01 10:00", "E", "D", 130_000),
        make_tx("y", "2026-12-01 10:00", "D", "C", 120_000),
        make_tx("x", "2026-12-01 10:00", "C", "B", 110_000),
        make_tx("w", "2026-12-01 10:00", "B", "A", 100_000),
    ]))
    (finding,) = detect_transit(records)
    assert finding.transaction_ids == ("z", "y", "x", "w")
    assert finding.primary_accounts == ("D", "C", "B")


def test_shared_intermediary_alone_keeps_fifo_pairs_separate() -> None:
    records = _build_records(make_df([
        make_tx("in_a", "2026-12-01 10:00", "A", "M", 150_000),
        make_tx("in_b", "2026-12-01 10:01", "B", "M", 150_000),
        make_tx("out_c", "2026-12-01 10:02", "M", "C", 140_000),
        make_tx("out_d", "2026-12-01 10:03", "M", "D", 140_000),
    ]))
    pairs = detect_transit(records)
    assert [f.transaction_ids for f in pairs] == [("in_a", "out_c"), ("in_b", "out_d")]
    assert pairs[0].metadata["chain_accounts"] == ["A", "M", "C"]
    assert pairs[0].metadata["transit_account"] == "M"


def test_closed_same_time_chain_uses_each_operation_once() -> None:
    records = _build_records(make_df([
        make_tx("a", "2026-12-01 10:00", "A", "B", 100_000),
        make_tx("b", "2026-12-01 10:00", "B", "C", 100_000),
        make_tx("c", "2026-12-01 10:00", "C", "A", 100_000),
    ]))
    (finding,) = detect_transit(records)
    assert finding.transaction_ids == ("a", "b", "c")
    assert finding.metadata["chain_accounts"] == ["A", "B", "C", "A"]
    assert set(finding.primary_accounts) == {"A", "B", "C"}
