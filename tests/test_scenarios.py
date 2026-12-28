"""Границы сценариев, независимые ожидания и воспроизводимость отчёта."""

from core.config import REQUIRED_COLUMNS
from core.load import load_transactions
from export import RESULTS_FILE
from scenarios import AMOUNTS, REPORT, build_report, generate_scenarios


def test_independent_cases_can_be_uploaded(tmp_path):
    before = RESULTS_FILE.read_bytes()
    report = build_report(tmp_path)
    assert report == REPORT.read_text(encoding="utf-8")
    assert RESULTS_FILE.read_bytes() == before
    files = list(tmp_path.glob("*.csv"))
    cases = list(generate_scenarios())
    assert len(files) == len(cases) == 14 * len(AMOUNTS)
    for case in cases:
        path = tmp_path / f"{case.name}.csv"
        assert path.read_bytes() == case.csv()
        data = load_transactions(path)
        assert not data.warnings
        assert tuple(data.df.columns) == REQUIRED_COLUMNS
        assert len(data.df) == len(case.transfers)
        assert f"(`{case.key}`)" in report


def test_boundaries_preserve_volume_and_intent():
    for amount in AMOUNTS:
        cases = {s.key: s for s in generate_scenarios() if s.volume == amount}
        for delay in (60, 61):
            case = cases[f"delay{delay}"]
            first, second = case.transfers
            assert case.expected and second[0] - first[0] == delay
            assert second[3] * 100 == amount * 95
        for count in (7, 8):
            case = cases[f"pool{count}"]
            payments = case.transfers[:-1]
            assert case.expected and len({row[1] for row in payments}) == count
            assert sum(row[3] for row in payments) == amount
        for count in (3, 7):
            case = cases[f"split{count}"]
            parts = case.transfers[1:]
            assert case.expected and len({row[2] for row in parts}) == count
            assert sum(row[3] for row in parts) * 100 == amount * 90
        assert cases["tickets"].transfers == cases["pool8"].transfers
        assert not cases["tickets"].expected


def test_expected_gaps_are_visible_in_report():
    # Пауза 61 мин, семь участников и семь частей обходят пороги основных правил.
    # У покупки билетов есть те же наблюдаемые признаки, что и у сбора с выводом.
    report = REPORT.read_text(encoding="utf-8")
    assert "| Операции | 27 / 111 | 54 / 114 |" in report
    assert "| Файлы | 3 / 18 | 9 / 24 |" in report
