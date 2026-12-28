"""Выборка по счёту и независимость оценок в отчёте аналитика."""

import csv
from codecs import BOM_UTF8
from io import StringIO

import pytest

from core.load import DataValidationError
from core.score import analyze_transactions
from export import account_report_csv, results_csv, review_csv
from tests.conftest import make_df, make_tx


def _read(report: bytes) -> list[dict[str, str]]:
    assert report.startswith(BOM_UTF8)
    return list(csv.DictReader(StringIO(report.decode("utf-8-sig"), newline="")))


def test_report_includes_only_related_operations_in_time_order() -> None:
    analysis = analyze_transactions(make_df([
        make_tx("0004", "2026-11-01 10:02:03", "001", "001", 11),
        make_tx("0003", "2026-11-01 10:01:03", "other", "another", 999),
        make_tx("0002", "2026-11-01 10:01:03", "001", "target", 15.5, age_days=1),
        make_tx("0001", "2026-11-01 10:00:03", "source", "001", 10),
    ]))
    rows = _read(account_report_csv(analysis, "001"))
    assert [r["ID операции"] for r in rows] == ["0001", "0002", "0004"]
    assert [r["Направление"] for r in rows] == ["Входящий", "Исходящий", "Самому себе"]
    assert all(r["Счёт"] == "001" for r in rows)
    assert rows[0]["Получатель"] == rows[1]["Отправитель"] == "001"
    assert rows[1]["Дата и время"] == "2026-11-01 10:01:03"
    assert rows[1]["Сумма, ₸"] == "15.5"
    assert rows[1]["Город"] == "Алматы"


def test_report_separates_collector_and_payer_from_transfer() -> None:
    rows = [
        make_tx(f"in-{i}", f"2026-11-01 09:0{i}:00", f"payer-{i}", "collector", 10_000)
        for i in range(8)
    ]
    rows.append(make_tx("out", "2026-11-01 12:00:00", "collector", "end", 75_000))
    analysis = analyze_transactions(make_df(rows))
    payer, = _read(account_report_csv(analysis, "payer-0"))
    collector = _read(account_report_csv(analysis, "collector"))
    assert len(collector) == 9
    assert payer["Скор счёта"] == "0"
    assert payer["Причины по счёту"] == ""
    assert payer["Скор операции"] == collector[0]["Скор операции"] == "70"
    assert int(collector[0]["Скор счёта"]) == max(int(r["Скор операции"]) for r in collector)
    assert "Сбор и вывод" in payer["Причины по операции"]
    assert collector[0]["Причины по счёту"] == payer["Причины по операции"]


def test_report_escapes_spreadsheet_formulas_without_changing_export() -> None:
    analysis = analyze_transactions(make_df([
        make_tx("=1+2", "2026-11-01 12:00", "+12", "@source", 100,
                city='Город, "центр"', channel="\t-123"),
    ]))
    original = results_csv(analysis.transactions)
    row, = _read(account_report_csv(analysis, "+12"))
    assert row["Счёт"] == row["Отправитель"] == "'+12"
    assert row["Получатель"] == "'@source"
    assert row["ID операции"] == "'=1+2"
    assert row["Город"] == 'Город, "центр"'
    assert row["Канал"] == "'\t-123"
    assert results_csv(analysis.transactions) == original


def test_report_for_unknown_account_raises_friendly_error() -> None:
    analysis = analyze_transactions(make_df([]))
    with pytest.raises(DataValidationError, match="Счёт не найден"):
        account_report_csv(analysis, "absent")


def test_marked_only():
    data = analyze_transactions(make_df([
        make_tx("x", "2026-12-01 10:00", "=first", "second", 1500),
        make_tx("y", "2026-12-01 10:30", "second", "third", 3500),
    ]))
    rows = _read(review_csv(data, {"=first", "third"}))
    assert {r["Счёт"] for r in rows} == {"'=first", "third"}
    assert {r["Операция с максимальным скором"] for r in rows} == {"x", "y"}
