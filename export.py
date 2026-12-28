"""Расчёт и выгрузка оценок операций для CLI и Streamlit."""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from core.load import CSVSource, DataValidationError, load_transactions
from core.score import AnalysisResult, analyze_transactions


PROJECT_DIR = Path(__file__).parent
DEMO_FILE = PROJECT_DIR / "data" / "transactions.csv"
RESULTS_FILE = PROJECT_DIR / "results.csv"


def results_csv(transactions: pd.DataFrame) -> bytes:
    """Обе выгрузки содержат все операции, включая строки с нулевым скором."""
    ordered = transactions.sort_values(["timestamp", "transaction_id"])
    return ordered[["transaction_id", "risk_score"]].to_csv(
        index=False, lineterminator="\n"
    ).encode("utf-8")


def account_report_csv(analysis: AnalysisResult, account: str, chain_ids: tuple[str, ...] = ()) -> bytes:
    """Один перевод на строку, со скором счёта и отдельной оценкой операции."""
    selected = analysis.accounts.loc[analysis.accounts.account_id == account]
    if selected.empty:
        raise DataValidationError("Счёт не найден в текущем наборе операций.")
    profile = selected.iloc[0]
    tx = analysis.transactions
    sent = tx.sender_account.eq(account)
    received = tx.receiver_account.eq(account)
    chain = tx.transaction_id.isin(chain_ids)
    related = tx.loc[sent | received | chain]
    related = related.sort_values(["timestamp", "transaction_id"])
    direction = related.sender_account.eq(account).map({True: "Исходящий", False: "Входящий"})
    direction.loc[related.sender_account == related.receiver_account] = "Самому себе"

    direction.loc[~(sent | received).loc[related.index]] = "Звено цепочки"
    report = pd.DataFrame({
        "Операций по счёту": int((sent | received).sum()),
        "Входящие, ₸": tx.loc[received, "amount"].sum(),
        "Исходящие, ₸": tx.loc[sent, "amount"].sum(),
        "В цепочке": chain.loc[related.index].map({True: "Да", False: "Нет"}),
        "Счёт": account,
        "Скор счёта": profile.risk_score,
        "Риск счёта": profile.risk_level,
        "Причины по счёту": profile.reasons_text,
        "ID операции": related.transaction_id,
        "Дата и время": related.timestamp.map(str),
        "Направление": direction,
        "Отправитель": related.sender_account,
        "Получатель": related.receiver_account,
        "Сумма, ₸": related.amount,
        "Канал": related.channel,
        "Город": related.city,
        "Возраст счёта отправителя, дней": related.sender_account_age_days,
        "Скор операции": related.risk_score,
        "Риск операции": related.risk_level,
        "Причины по операции": related.reasons_text,
    })

    return _report_bytes(report)


def review_csv(analysis: AnalysisResult, marked: set[str]) -> bytes:
    """Скачать все отметки текущего файла, независимо от поискового фильтра."""
    labels = {
        "account_id": "Счёт", "risk_score": "Скор", "risk_level": "Уровень риска",
        "score_transaction_id": "Операция с максимальным скором",
        "tx_count": "Операций", "total_in": "Входящие, ₸", "total_out": "Исходящие, ₸",
        "reasons_text": "Причины",
    }
    selected = analysis.accounts.account_id.isin(marked)
    return _report_bytes(analysis.accounts.loc[selected, list(labels)].rename(columns=labels))


def _report_bytes(report: pd.DataFrame) -> bytes:
    # Некоторые табличные редакторы вычисляют формулы даже внутри кавычек CSV.
    def as_text(value: object) -> object:
        if not isinstance(value, str):
            return value
        if value.lstrip().startswith(("=", "+", "-", "@")):
            value = "'" + value
        return value.replace("<", "&lt;").replace(">", "&gt;")

    return report.map(as_text).to_csv(index=False, lineterminator="\r\n").encode("utf-8-sig")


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
