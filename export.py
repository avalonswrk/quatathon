"""Расчёт и выгрузка оценок операций для CLI и Streamlit."""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from core.load import CSVSource, DataValidationError, load_transactions
from core.score import analyze_transactions


PROJECT_DIR = Path(__file__).parent
DEMO_FILE = PROJECT_DIR / "data" / "transactions.csv"
RESULTS_FILE = PROJECT_DIR / "results.csv"


def results_csv(transactions: pd.DataFrame) -> bytes:
    """Обе выгрузки содержат все операции, включая строки с нулевым скором."""
    ordered = transactions.sort_values(["timestamp", "transaction_id"])
    return ordered[["transaction_id", "risk_score"]].to_csv(
        index=False, lineterminator="\n"
    ).encode("utf-8")


def export(source: CSVSource = DEMO_FILE, output: Path = RESULTS_FILE) -> int:
    loaded = load_transactions(source)
    analysis = analyze_transactions(loaded.df)
    output.write_bytes(results_csv(analysis.transactions))
    return loaded.summary.transaction_count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Рассчитать риск и записать results.csv")
    parser.add_argument("csv", nargs="?", type=Path, default=DEMO_FILE,
                        help="входной CSV (по умолчанию data/transactions.csv)")
    args = parser.parse_args()
    try:
        count = export(args.csv)
    except (DataValidationError, OSError) as exc:
        parser.exit(1, f"Ошибка экспорта: {exc}\n")
    print(f"Создан results.csv. Операций: {count}.")
