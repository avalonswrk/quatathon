"""Загрузка и проверка CSV-файла транзакций для TRACE Lite."""

from __future__ import annotations

import warnings as pywarnings
import csv
import io
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, TextIO, Union

import numpy as np
import pandas as pd

from core.config import REQUIRED_COLUMNS

CSVSource = Union[str, Path, bytes, BinaryIO, TextIO]


class DataValidationError(ValueError):
    """Понятная пользователю ошибка при загрузке или проверке CSV."""


@dataclass(frozen=True)
class DatasetSummary:
    """Сводка по загруженному набору транзакций."""

    transaction_count: int
    account_count: int
    sender_count: int
    receiver_count: int
    total_amount: float
    date_min: pd.Timestamp
    date_max: pd.Timestamp


@dataclass(frozen=True)
class LoadResult:
    """Результат успешной загрузки CSV."""

    df: pd.DataFrame
    summary: DatasetSummary
    warnings: list[str] = field(default_factory=list)


def _format_examples(values: list[str], limit: int = 5) -> str:
    shown = values[:limit]
    text = ", ".join(shown)
    if len(values) > limit:
        text += f" и ещё {len(values) - limit}"
    return text


def _read_raw_csv(source: CSVSource) -> pd.DataFrame:
    """Читает CSV в сыром строковом виде, преобразуя системные ошибки в понятные."""
    if isinstance(source, (str, Path)):
        path = Path(source)
        if not path.exists():
            raise DataValidationError(f"Файл не найден: {path}.")
        if not path.is_file():
            raise DataValidationError(f"Указанный путь не является файлом: {path}.")
        try:
            raw_bytes = path.read_bytes()
        except OSError as exc:
            raise DataValidationError(f"Не удалось прочитать файл {path}: {exc}.") from exc
        buffer: io.StringIO = _decode_bytes(raw_bytes)
    elif isinstance(source, bytes):
        buffer = _decode_bytes(source)
    elif hasattr(source, "read"):
        if hasattr(source, "seek"):
            try:
                source.seek(0)
            except (OSError, io.UnsupportedOperation):
                pass
        data = source.read()
        if isinstance(data, bytes):
            buffer = _decode_bytes(data)
        elif isinstance(data, str):
            buffer = io.StringIO(data)
        else:
            raise DataValidationError(
                "Неподдерживаемый источник данных: ожидается путь к файлу или поток CSV."
            )
    else:
        raise DataValidationError(
            "Неподдерживаемый источник данных: ожидается путь к файлу, байты или поток CSV."
        )

    content = buffer.getvalue()
    if not content.strip():
        raise DataValidationError("Файл пуст: нет заголовков и транзакций.")
    if "\x00" in content:
        raise DataValidationError("Файл содержит нулевые байты. Сохраните CSV в кодировке UTF-8.")

    try:
        header_row = next(
            (
                row
                for row in csv.reader(io.StringIO(content))
                if row and any(col.strip() for col in row)
            ),
            None,
        )
    except csv.Error as exc:
        raise DataValidationError(
            f"Не удалось разобрать заголовок CSV (проверьте разделители и кавычки): {exc}."
        ) from exc

    if not header_row:
        raise DataValidationError("Файл пуст: не найдены заголовки CSV.")

    if len(header_row) == 1 and ";" in header_row[0]:
        raise DataValidationError("В файле разделитель «;». Сохраните CSV с запятыми.")
    normalized_headers = [col.strip() for col in header_row]
    if len(normalized_headers) != len(set(normalized_headers)):
        duplicates = sorted(
            {c for c in normalized_headers if normalized_headers.count(c) > 1}
        )
        raise DataValidationError(
            f"В CSV обнаружены повторяющиеся колонки: {', '.join(duplicates)}."
        )

    try:
        raw = pd.read_csv(
            io.StringIO(content),
            dtype=str,
            keep_default_na=False,
        )
    except pd.errors.EmptyDataError as exc:
        raise DataValidationError("Файл пуст: не найдены заголовки CSV.") from exc
    except pd.errors.ParserError as exc:
        raise DataValidationError(
            f"Не удалось разобрать структуру CSV (проверьте разделители и кавычки): {exc}."
        ) from exc
    except Exception as exc:
        raise DataValidationError(f"Ошибка при чтении CSV: {exc}.") from exc

    # При лишнем поле в первой записи pandas может принять начало строки за индекс.
    if not isinstance(raw.index, pd.RangeIndex):
        raise DataValidationError(
            "В строках CSV больше полей, чем в заголовке. "
            "Проверьте разделители и заключите значения с запятыми в кавычки."
        )
    return raw


def _decode_bytes(raw_bytes: bytes) -> io.StringIO:
    if not raw_bytes:
        raise DataValidationError("Файл пуст: размер 0 байт.")
    try:
        return io.StringIO(raw_bytes.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise DataValidationError(
            "Не удалось прочитать файл в кодировке UTF-8. "
            "Сохраните CSV в формате UTF-8 и повторите загрузку."
        ) from exc


def _validate_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    raw_cols = [str(c).strip() for c in df.columns]
    if len(raw_cols) != len(set(raw_cols)):
        duplicates = sorted({c for c in raw_cols if raw_cols.count(c) > 1})
        raise DataValidationError(
            f"В CSV обнаружены повторяющиеся колонки: {', '.join(duplicates)}."
        )
    df.columns = raw_cols

    missing = [col for col in REQUIRED_COLUMNS if col not in df.columns]
    if missing:
        raise DataValidationError(
            f"В CSV отсутствуют обязательные колонки: {', '.join(missing)}. "
            f"Ожидаются: {', '.join(REQUIRED_COLUMNS)}."
        )

    if df.empty:
        raise DataValidationError("В CSV присутствуют заголовки, но нет ни одной транзакции.")

    return df


def _validate_non_empty_text(series: pd.Series, column_name: str, row_numbers: pd.Series) -> pd.Series:
    cleaned = series.astype(str).str.strip()
    empty_mask = cleaned == ""
    if empty_mask.any():
        bad_rows = [str(int(n)) for n in row_numbers[empty_mask].tolist()]
        raise DataValidationError(
            f"В колонке «{column_name}» обнаружены пустые значения "
            f"в строках CSV: {_format_examples(bad_rows)}."
        )
    return cleaned


def _parse_timestamps(
    raw_ts: pd.Series,
    row_numbers: pd.Series,
    warnings: list[str],
) -> pd.Series:
    cleaned = raw_ts.astype(str).str.strip()
    empty_mask = cleaned == ""
    if empty_mask.any():
        bad_rows = [str(int(n)) for n in row_numbers[empty_mask].tolist()]
        raise DataValidationError(
            f"В колонке «timestamp» обнаружены пустые значения "
            f"в строках CSV: {_format_examples(bad_rows)}."
        )

    converted_to_utc = False
    try:
        with pywarnings.catch_warnings():
            pywarnings.filterwarnings("error", category=FutureWarning, message=".*mixed time zones.*")
            parsed = pd.to_datetime(cleaned, errors="coerce", format="mixed")
    except (ValueError, FutureWarning):
        parsed = pd.to_datetime(cleaned, errors="coerce", format="mixed", utc=True)
        converted_to_utc = True
        warnings.append(
            "Обнаружены даты с разными часовыми поясами: время приведено к UTC."
        )

    if parsed.dtype == object:
        # Смешанные часовые пояса в некоторых версиях pandas возвращают object.
        parsed = pd.to_datetime(cleaned, errors="coerce", format="mixed", utc=True)
        converted_to_utc = True
        warnings.append(
            "Обнаружены даты с разными часовыми поясами: время приведено к UTC."
        )

    nat_mask = parsed.isna()
    if nat_mask.any():
        bad_rows = [str(int(n)) for n in row_numbers[nat_mask].tolist()]
        bad_vals = [repr(v) for v in cleaned[nat_mask].tolist()[:3]]
        raise DataValidationError(
            f"Некорректный формат даты/времени в колонке «timestamp» "
            f"(строки CSV: {_format_examples(bad_rows)}; примеры: {', '.join(bad_vals)})."
        )

    if isinstance(parsed.dtype, pd.DatetimeTZDtype):
        # Для единого часового пояса сохраняем локальное время суток
        # (важно для правила ночных операций 00:00–05:00).
        if not converted_to_utc:
            parsed = parsed.dt.tz_localize(None)
        else:
            parsed = parsed.dt.tz_convert("UTC").dt.tz_localize(None)

    return parsed


def _parse_amounts(raw_amount: pd.Series, row_numbers: pd.Series) -> pd.Series:
    cleaned = raw_amount.astype(str).str.strip().str.replace(" ", "", regex=False)
    numeric = pd.to_numeric(cleaned, errors="coerce")

    bad_format_mask = numeric.isna() | ~np.isfinite(numeric)
    if bad_format_mask.any():
        bad_rows = [str(int(n)) for n in row_numbers[bad_format_mask].tolist()]
        bad_vals = [repr(v) for v in raw_amount[bad_format_mask].tolist()[:3]]
        raise DataValidationError(
            f"Некорректные числовые значения в колонке «amount» "
            f"(строки CSV: {_format_examples(bad_rows)}; примеры: {', '.join(bad_vals)})."
        )

    non_positive_mask = numeric <= 0
    if non_positive_mask.any():
        bad_rows = [str(int(n)) for n in row_numbers[non_positive_mask].tolist()]
        raise DataValidationError(
            f"Сумма в колонке «amount» должна быть больше 0 "
            f"(строки CSV: {_format_examples(bad_rows)})."
        )

    return numeric.astype("float64")


def _parse_account_age(raw_age: pd.Series, row_numbers: pd.Series) -> pd.Series:
    cleaned = raw_age.astype(str).str.strip()
    numeric = pd.to_numeric(cleaned, errors="coerce")

    bad_mask = numeric.isna() | ~np.isfinite(numeric) | (numeric >= 2**63)
    if bad_mask.any():
        bad_rows = [str(int(n)) for n in row_numbers[bad_mask].tolist()]
        bad_vals = [repr(v) for v in raw_age[bad_mask].tolist()[:3]]
        raise DataValidationError(
            f"Некорректные значения в колонке «sender_account_age_days» "
            f"(строки CSV: {_format_examples(bad_rows)}; примеры: {', '.join(bad_vals)})."
        )

    negative_mask = numeric < 0
    if negative_mask.any():
        bad_rows = [str(int(n)) for n in row_numbers[negative_mask].tolist()]
        raise DataValidationError(
            f"Возраст счёта в колонке «sender_account_age_days» не может быть отрицательным "
            f"(строки CSV: {_format_examples(bad_rows)})."
        )

    non_int_mask = (numeric % 1) != 0
    if non_int_mask.any():
        bad_rows = [str(int(n)) for n in row_numbers[non_int_mask].tolist()]
        raise DataValidationError(
            f"Возраст счёта в колонке «sender_account_age_days» должен быть целым числом дней "
            f"(строки CSV: {_format_examples(bad_rows)})."
        )

    return numeric.astype("int64")


def _clean_label_column(series: pd.Series, column_name: str, warnings: list[str]) -> pd.Series:
    cleaned = series.astype(str).str.strip()
    empty_count = int((cleaned == "").sum())
    if empty_count > 0:
        cleaned = cleaned.replace("", "не указано")
        warnings.append(
            f"В колонке «{column_name}» заполнены пустые значения ({empty_count} шт.) "
            f"меткой «не указано»."
        )
    return cleaned


def load_transactions(source: CSVSource) -> LoadResult:
    """Загружает, проверяет и нормализует CSV транзакций.

    Выбрасывает ``DataValidationError`` с понятным сообщением на русском,
    если файл повреждён, пуст или содержит некорректные колонки/типы.
    """
    raw_df = _read_raw_csv(source)
    raw_df = _validate_columns(raw_df)

    # Нумерация строк как в CSV-файле (строка 1 — заголовок).
    row_numbers = pd.Series(np.arange(2, len(raw_df) + 2), index=raw_df.index)
    warnings: list[str] = []

    tx_id = _validate_non_empty_text(raw_df["transaction_id"], "transaction_id", row_numbers)
    dup_mask = tx_id.duplicated(keep=False)
    if dup_mask.any():
        dups = sorted(tx_id[dup_mask].unique().tolist())
        raise DataValidationError(
            f"Обнаружены повторяющиеся «transaction_id»: {_format_examples(dups)}."
        )

    sender = _validate_non_empty_text(raw_df["sender_account"], "sender_account", row_numbers)
    receiver = _validate_non_empty_text(raw_df["receiver_account"], "receiver_account", row_numbers)
    timestamp = _parse_timestamps(raw_df["timestamp"], row_numbers, warnings)
    amount = _parse_amounts(raw_df["amount"], row_numbers)
    age_days = _parse_account_age(raw_df["sender_account_age_days"], row_numbers)
    channel = _clean_label_column(raw_df["channel"], "channel", warnings)
    city = _clean_label_column(raw_df["city"], "city", warnings)

    df = pd.DataFrame(
        {
            "transaction_id": tx_id,
            "timestamp": timestamp,
            "sender_account": sender,
            "receiver_account": receiver,
            "amount": amount,
            "channel": channel,
            "city": city,
            "sender_account_age_days": age_days,
        }
    )

    extra_cols = [col for col in raw_df.columns if col not in REQUIRED_COLUMNS]
    for col in extra_cols:
        df[col] = raw_df[col]

    self_transfer_count = int((df["sender_account"] == df["receiver_account"]).sum())
    if self_transfer_count > 0:
        warnings.append(
            f"Обнаружены переводы самому себе ({self_transfer_count} шт.). "
            "Они сохранены, но исключаются из цепочек посредников."
        )

    df = df.sort_values(["timestamp", "transaction_id"], kind="mergesort").reset_index(drop=True)

    senders = set(df["sender_account"].tolist())
    receivers = set(df["receiver_account"].tolist())
    with np.errstate(over="ignore"):
        total_amount = float(df["amount"].sum())
    if not np.isfinite(total_amount):
        raise DataValidationError("Общая сумма операций слишком велика. Проверьте колонку «amount».")
    summary = DatasetSummary(
        transaction_count=len(df),
        account_count=len(senders | receivers),
        sender_count=len(senders),
        receiver_count=len(receivers),
        total_amount=total_amount,
        date_min=df["timestamp"].min(),
        date_max=df["timestamp"].max(),
    )
    return LoadResult(df=df, summary=summary, warnings=warnings)
