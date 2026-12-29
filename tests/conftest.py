"""Общие фикстуры и фабрики синтетических транзакций для тестов TRACE Lite."""

from __future__ import annotations

import io
from typing import Any

import pandas as pd

from core.config import REQUIRED_COLUMNS


def make_tx(
    tx_id: str,
    timestamp: str,
    sender: str,
    receiver: str,
    amount: float,
    *,
    channel: str = "app",
    city: str = "Алматы",
    age_days: int = 180,
) -> dict[str, Any]:
    return {
        "transaction_id": tx_id,
        "timestamp": timestamp,
        "sender_account": sender,
        "receiver_account": receiver,
        "amount": amount,
        "channel": channel,
        "city": city,
        "sender_account_age_days": age_days,
    }


def make_df(rows: list[dict[str, Any]]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=list(REQUIRED_COLUMNS))
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df["amount"] = df["amount"].astype("float64")
    df["sender_account_age_days"] = df["sender_account_age_days"].astype("int64")
    return df


def rows_to_csv_bytes(rows: list[dict[str, Any]], encoding: str = "utf-8") -> bytes:
    df = pd.DataFrame(rows, columns=list(REQUIRED_COLUMNS))
    buf = io.StringIO()
    df.to_csv(buf, index=False)
    return buf.getvalue().encode(encoding)
