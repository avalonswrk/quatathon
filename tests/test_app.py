"""Проверки реального сценария Streamlit без сетевого сервера."""

from io import BytesIO
from pathlib import Path

import pandas as pd
import streamlit as st
from streamlit.testing.v1 import AppTest

from export import DEMO_FILE, PROJECT_DIR, export
from tests.conftest import make_tx, rows_to_csv_bytes


def _app() -> AppTest:
    return AppTest.from_file(str(PROJECT_DIR / "app.py"), default_timeout=20).run()


def _check_scores(app: AppTest, source: bytes, tmp_path: Path) -> None:
    assert not app.exception and not app.error
    assert [tab.label for tab in app.tabs] == ["Данные", "Риски", "Граф"]
    output = tmp_path / "results.csv"
    export(source, output)
    saved = pd.read_csv(output, dtype={"transaction_id": str})
    shown = app.tabs[1].dataframe[0].value
    assert shown.risk_score.is_monotonic_decreasing
    assert shown.transaction_id.is_unique
    pd.testing.assert_frame_equal(
        shown[["transaction_id", "risk_score"]].sort_values("transaction_id").reset_index(drop=True),
        saved.sort_values("transaction_id").reset_index(drop=True),
    )


def test_demo_ui_scores_match_export_and_review_can_be_removed(tmp_path: Path) -> None:
    app = _app()
    _check_scores(app, DEMO_FILE.read_bytes(), tmp_path)
    assert len(app.tabs[0].dataframe[0].value) == 1000
    assert len(app.tabs[1].dataframe[0].value) == 1000
    assert any("Скор — подсказка, а не обвинение" in x.proto.body for x in app.get("html"))
    assert app.tabs[2].get("iframe")
    account = app.tabs[2].selectbox[-1].value
    app.tabs[2].button[-1].click().run()
    app.tabs[1].radio[0].set_value("На проверке").run()
    assert app.tabs[1].dataframe[0].value.account_id.tolist() == [account]
    app.radio(key="radius").set_value("2 шага").run()
    assert app.tabs[2].get("iframe") and not app.exception
    app.tabs[2].button[-1].click().run()
    assert not app.exception and not app.session_state["marked"]
    assert app.tabs[1].info


def test_data_tab_filters_by_risk_level_and_query() -> None:
    app = _app()
    app.tabs[0].selectbox[0].set_value("высокий").run()
    high_df = app.tabs[0].dataframe[0].value
    assert len(high_df) == 100
    assert (high_df["risk_score"] >= 70).all()
    app.tabs[0].text_input[0].set_value("T000804").run()
    assert app.tabs[0].dataframe[0].value["transaction_id"].tolist() == ["T000804"]


def test_upload_replaces_data_and_rejects_bad_file(monkeypatch, tmp_path: Path) -> None:
    # В AppTest 1.51 нет виджета для выбора файла. Подменяем только его ответ.
    data = rows_to_csv_bytes([
        make_tx("0001", "2026-10-01 10:00", "sender", "first", 130_000),
        make_tx("0002", "2026-10-01 10:30", "first", "second", 120_000),
        make_tx("0003", "2026-10-01 11:00", "second", "end", 110_000),
        make_tx("0004", "2026-10-01 11:30", "other", "end", 10),
    ])
    upload = BytesIO(data)
    upload.name = "test.csv"
    monkeypatch.setattr(st, "file_uploader", lambda *args, **kwargs: upload)
    app = _app()
    _check_scores(app, data, tmp_path)
    app.radio(key="radius").set_value("Вся цепочка").run()
    graph = app.tabs[2].get("iframe")[0].proto.srcdoc.rsplit("<script>", 1)[1]
    assert all(tx_id in graph for tx_id in ("0001", "0002", "0003"))
    assert "0004" not in graph
    app.tabs[2].button[-1].click().run()
    assert app.session_state["marked"]
    upload = BytesIO(b"transaction_id,amount\nwrong,10")
    upload.name = "invalid.csv"
    app.run()
    assert not app.exception and app.error and not app.dataframe
    assert any("sender_account" in t.value for t in app.text)
    upload = None
    app.button[0].click().run()
    assert not app.exception and not app.session_state["marked"]
    assert len(app.tabs[1].dataframe[0].value) == 1000


def test_thresholds_and_report():
    app = _app()
    assert "Скачать отчёт по счёту" in [x.label for x in app.get("download_button")]
    base = app.metric[0].value
    app.slider(key="series_count").set_value(7).run()
    assert not app.exception and int(app.metric[0].value) == int(base) - 16
    assert "Скачать results_what_if.csv" in [x.label for x in app.get("download_button")]
    next(x for x in app.button if x.label == "Сбросить пороги").click().run()
    assert not app.exception and app.metric[0].value == base
    saved = pd.read_csv(PROJECT_DIR / "results.csv").set_index("transaction_id")
    shown = app.tabs[1].dataframe[0].value.set_index("transaction_id")
    pd.testing.assert_series_equal(saved.risk_score.sort_index(), shown.risk_score.sort_index())


def test_trail_ui_and_review_export():
    app = _app()
    assert "Почему не тревога" in [x.label for x in app.tabs[1].expander]
    app.tabs[1].text_input[0].set_value("T000803").run()
    app.radio(key="graph_mode").set_value("След денег").run()
    assert not app.exception
    tab = app.tabs[2]
    totals = tab.get("html")[0].proto.body
    assert "900 000 ₸" in totals and "846 900 ₸" in totals
    assert "873 000 ₸" in tab.markdown[0].value
    assert "Скачать след" in [x.label for x in tab.get("download_button")]
    assert len(tab.dataframe[0].value) == 7
    tab.slider[0].set_value(2).run()
    assert "2 / 7" in app.tabs[2].get("iframe")[0].proto.srcdoc
    assert not app.exception
    app.tabs[2].button[0].click().run()
    assert "Скачать список на проверке" in [x.label for x in app.get("download_button")]
    app.tabs[1].radio[0].set_value("На проверке").run()
    assert not app.exception
    select = next(x for x in app.tabs[2].selectbox if x.label == "Стартовая операция счёта")
    assert any("T000803" in x for x in select.options)
    select.set_value("T000803").run()
    assert "846 900 ₸" in app.tabs[2].get("html")[0].proto.body


def test_trail_no_forward_links_and_breakdown():
    app = _app()
    app.tabs[1].text_input[0].set_value("T000315").run()
    assert any("Резкий выброс суммы <b>70</b>" in x.proto.body and
               "сигналы <b>10</b>" in x.proto.body for x in app.tabs[1].get("html"))
    app.tabs[1].text_input[0].set_value("T000097").run()
    app.radio(key="graph_mode").set_value("След денег").run()
    app.selectbox(key="direction").set_value("Куда ушли").run()
    assert not app.exception and not app.tabs[2].slider
    assert "Продолжения" in app.tabs[2].markdown[0].value


def test_full_flow_from_middle_and_card_mark():
    app = _app()
    app.tabs[1].text_input[0].set_value("T000803").run()
    assert not app.exception
    assert any("Вклад сигналов" in h.proto.body and "Жар" in h.proto.body for h in app.tabs[1].get("html"))
    app.button(key="mark_card").click().run()
    assert not app.exception and len(app.session_state["marked"]) == 1
    assert app.tabs[1].dataframe[0].value.review.tolist() == ["✓"]
    assert any("Счетов на проверке · 1" in x.value for x in app.tabs[1].caption)
    app.radio(key="radius").set_value("Вся цепочка").run()
    assert not app.exception
    assert set(app.tabs[2].dataframe[0].value.transaction_id) == {
        "T000803", "T000804", "T000805", "T000806", "T000808", "T000809", "T000810",
    }
    assert "История переводов" in app.tabs[2].get("iframe")[0].proto.srcdoc
    app.button(key="mark_graph").click().run()
    assert not app.exception and not app.session_state["marked"]
