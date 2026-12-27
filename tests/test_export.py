"""Выгрузка оценок целиком, без потери идентификаторов и нулевых оценок."""

from pathlib import Path

import pandas as pd
import pytest

from core.load import DataValidationError
from export import export
from tests.conftest import make_tx, rows_to_csv_bytes


def test_export_includes_every_operation_and_preserves_ids(tmp_path: Path) -> None:
    data = rows_to_csv_bytes([
        make_tx("0003", "2026-12-01 12:15", "middle", "end", 99_000),
        make_tx("0001", "2026-12-01 11:00", "start", "other", 400),
        make_tx("0002", "2026-12-01 12:00", "start", "middle", 110_000),
    ])
    output = tmp_path / "results.csv"
    assert export(data, output) == 3
    frame = pd.read_csv(output, dtype={"transaction_id": str})
    assert list(frame.columns) == ["transaction_id", "risk_score"]
    assert frame.transaction_id.tolist() == ["0001", "0002", "0003"]
    assert frame.risk_score.tolist() == [0, 75, 75]


def test_invalid_csv_keeps_existing_results(tmp_path: Path) -> None:
    output = tmp_path / "results.csv"
    output.write_bytes(b"previous")
    with pytest.raises(DataValidationError):
        export(b"wrong,header\n1,2", output)
    assert output.read_bytes() == b"previous"


def test_committed_demo(tmp_path):
    from export import DEMO_FILE, RESULTS_FILE
    output = tmp_path / "results.csv"
    assert export(DEMO_FILE, output) == 1000
    assert output.read_bytes() == RESULTS_FILE.read_bytes()
    scores = pd.read_csv(output)
    assert scores.transaction_id.is_unique
    assert set(scores.transaction_id) == set(pd.read_csv(DEMO_FILE).transaction_id)
    assert scores.risk_score.between(0, 100).all()
    assert pd.api.types.is_integer_dtype(scores.risk_score)
