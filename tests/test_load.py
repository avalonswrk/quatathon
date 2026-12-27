"""Тесты модуля загрузки и проверки CSV (core/load.py)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from core.load import DataValidationError, load_transactions
from tests.conftest import make_tx, rows_to_csv_bytes


def test_load_valid_csv_file_and_summary(tmp_path: Path) -> None:
    rows = [
        make_tx("T2", "2026-12-01 12:00:00", "00123", "ACC_B", 50_000, age_days=45),
        make_tx("T1", "2026-12-01 10:00:00", "ACC_A", "00123", 150_000, age_days=10),
    ]
    csv_path = tmp_path / "tx.csv"
    csv_path.write_bytes(rows_to_csv_bytes(rows))

    result = load_transactions(csv_path)

    assert result.warnings == []
    assert list(result.df["transaction_id"]) == ["T1", "T2"]
    # Ведущие нули номера счёта должны сохраняться.
    assert "00123" in set(result.df["sender_account"])
    assert result.summary.transaction_count == 2
    assert result.summary.account_count == 3
    assert result.summary.sender_count == 2
    assert result.summary.receiver_count == 2
    assert result.summary.total_amount == pytest.approx(200_000.0)


def test_load_utf8_bom_and_stream() -> None:
    rows = [make_tx("T1", "2026-12-01 10:00:00", "A", "B", 1000)]
    raw = rows_to_csv_bytes(rows, encoding="utf-8-sig")

    result = load_transactions(io.BytesIO(raw))
    assert len(result.df) == 1
    assert result.df.loc[0, "transaction_id"] == "T1"


def test_load_missing_file_raises_friendly_error(tmp_path: Path) -> None:
    with pytest.raises(DataValidationError, match="Файл не найден"):
        load_transactions(tmp_path / "missing.csv")


def test_load_empty_file_raises() -> None:
    with pytest.raises(DataValidationError, match="пуст"):
        load_transactions(b"")


def test_load_headers_only_raises() -> None:
    header = (
        "transaction_id,timestamp,sender_account,receiver_account,"
        "amount,channel,city,sender_account_age_days\n"
    ).encode("utf-8")
    with pytest.raises(DataValidationError, match="нет ни одной транзакции"):
        load_transactions(header)


def test_load_missing_columns_lists_names() -> None:
    bad = b"transaction_id,timestamp,amount\nT1,2026-12-01 10:00:00,1000\n"
    with pytest.raises(DataValidationError, match="sender_account"):
        load_transactions(bad)


def test_load_duplicate_columns_raises() -> None:
    bad = (
        b"transaction_id,transaction_id,timestamp,sender_account,receiver_account,"
        b"amount,channel,city,sender_account_age_days\n"
        b"T1,T1,2026-12-01 10:00:00,A,B,100,app,Almaty,10\n"
    )
    with pytest.raises(DataValidationError, match="повторяющиеся колонки"):
        load_transactions(bad)


def test_extra_field_is_not_accepted_as_an_index() -> None:
    data = rows_to_csv_bytes([make_tx("T1", "2026-12-01 10:00:00", "A", "B", 1000)])
    with pytest.raises(DataValidationError, match="больше полей"):
        load_transactions(data.replace(b"T1,", b"prefix,T1,"))

    # То же значение допустимо, когда в заголовке есть дополнительная колонка.
    header, row = data.split(b"\n", 1)
    result = load_transactions(b"note," + header + b'\n"prefix, quoted",' + row)
    assert result.df.loc[0, "transaction_id"] == "T1"
    assert result.df.loc[0, "note"] == "prefix, quoted"


def test_null_byte_cannot_truncate_account() -> None:
    data = rows_to_csv_bytes([make_tx("T1", "2026-12-01 10:00:00", "A\x00B", "B", 1000)])
    with pytest.raises(DataValidationError, match="нулевые байты"):
        load_transactions(data)


def test_load_duplicate_transaction_id_raises() -> None:
    rows = [
        make_tx("DUP1", "2026-12-01 10:00:00", "A", "B", 1000),
        make_tx("DUP1", "2026-12-01 11:00:00", "B", "C", 2000),
    ]
    with pytest.raises(DataValidationError, match="повторяющиеся «transaction_id»"):
        load_transactions(rows_to_csv_bytes(rows))


def test_load_bad_timestamp_raises() -> None:
    rows = [make_tx("T1", "not-a-date", "A", "B", 1000)]
    with pytest.raises(DataValidationError, match="timestamp"):
        load_transactions(rows_to_csv_bytes(rows))


def test_load_same_timezone_preserves_local_hour() -> None:
    rows = [make_tx("T1", "2026-12-01T02:30:00+05:00", "A", "B", 1000)]
    result = load_transactions(rows_to_csv_bytes(rows))
    assert result.df.loc[0, "timestamp"].hour == 2


def test_load_mixed_timezones_warns_and_normalizes() -> None:
    rows = [
        make_tx("T1", "2026-12-01T10:00:00+05:00", "A", "B", 1000),
        make_tx("T2", "2026-12-01T10:00:00+00:00", "B", "C", 1000),
    ]
    result = load_transactions(rows_to_csv_bytes(rows))
    assert any("часовыми поясами" in w for w in result.warnings)
    assert result.df.loc[0, "timestamp"].hour == 5
    assert result.df.loc[1, "timestamp"].hour == 10


def test_mixed_time_formats_retain_timezone_conversion() -> None:
    rows = [
        make_tx("T1", "2026-12-01T10:00:00+05:00", "A", "B", 1000),
        make_tx("T2", "2026-12-01 10:00+00:00", "B", "C", 2000),
    ]
    result = load_transactions(rows_to_csv_bytes(rows))
    assert result.df["timestamp"].dt.hour.tolist() == [5, 10]


@pytest.mark.parametrize("bad_amount", ["abc", "0", "-500", "inf", "NaN", ""])
def test_load_invalid_amount_raises(bad_amount: str) -> None:
    csv_bytes = (
        "transaction_id,timestamp,sender_account,receiver_account,"
        "amount,channel,city,sender_account_age_days\n"
        f"T1,2026-12-01 10:00:00,A,B,{bad_amount},app,Almaty,10\n"
    ).encode("utf-8")
    with pytest.raises(DataValidationError, match="amount|Сумма"):
        load_transactions(csv_bytes)


def test_total_must_be_finite() -> None:
    rows = [
        make_tx("T1", "2026-12-01 10:00:00", "A", "B", 1e308),
        make_tx("T2", "2026-12-01 11:00:00", "B", "C", 1e308),
    ]
    with pytest.raises(DataValidationError, match="Общая сумма"):
        load_transactions(rows_to_csv_bytes(rows))


@pytest.mark.parametrize("bad_age", ["-1", "12.5", "old", "", str(2**63)])
def test_load_invalid_account_age_raises(bad_age: str) -> None:
    csv_bytes = (
        "transaction_id,timestamp,sender_account,receiver_account,"
        "amount,channel,city,sender_account_age_days\n"
        f"T1,2026-12-01 10:00:00,A,B,1000,app,Almaty,{bad_age}\n"
    ).encode("utf-8")
    with pytest.raises(DataValidationError, match="sender_account_age_days|Возраст"):
        load_transactions(csv_bytes)


def test_load_blank_city_and_self_transfer_produce_warnings() -> None:
    rows = [
        make_tx("T1", "2026-12-01 10:00:00", "A", "A", 1000, city="", channel=" "),
    ]
    result = load_transactions(rows_to_csv_bytes(rows))
    assert result.df.loc[0, "city"] == "не указано"
    assert result.df.loc[0, "channel"] == "не указано"
    assert any("city" in w for w in result.warnings)
    assert any("channel" in w for w in result.warnings)
    assert any("самому себе" in w for w in result.warnings)


def test_load_non_utf8_raises_friendly_error() -> None:
    bad_bytes = "transaction_id\nпривет".encode("cp1251")
    with pytest.raises(DataValidationError, match="UTF-8"):
        load_transactions(bad_bytes)
