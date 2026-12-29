"""Проверки реального сценария Streamlit без сетевого сервера."""

from io import BytesIO
from types import SimpleNamespace
from pathlib import Path

import pandas as pd
import streamlit as st
from streamlit.testing.v1 import AppTest

from export import DEMO_FILE, PROJECT_DIR, export, review_csv
from tests.conftest import make_tx, rows_to_csv_bytes


def _app() -> AppTest:
    return AppTest.from_file(str(PROJECT_DIR / "app.py"), default_timeout=20).run()


def _check_scores(app: AppTest, source: bytes, tmp_path: Path) -> None:
    assert not app.exception and not app.error
    assert [tab.label for tab in app.tabs] == ["Данные", "Риски", "Граф"]
    output = tmp_path / "results.csv"
    export(source, output)
    saved = pd.read_csv(output, dtype={"transaction_id": str})
    if len(saved) > 15:
        app.selectbox(key="risk_size").set_value(50).run()
    pages = []
    while True:
        assert not app.exception
        pages.append(app.tabs[1].dataframe[0].value)
        if app.button(key="risk_next").disabled:
            break
        assert len(pages) < len(saved)
        app.button(key="risk_next").click().run()
    shown = pd.concat(pages, ignore_index=True)
    if len(saved) > 15:
        app.selectbox(key="risk_size").set_value(15).run()
    assert shown.risk_score.is_monotonic_decreasing
    assert shown.transaction_id.is_unique
    pd.testing.assert_frame_equal(
        shown[["transaction_id", "risk_score"]].sort_values("transaction_id").reset_index(drop=True),
        saved.sort_values("transaction_id").reset_index(drop=True),
    )


def test_demo_ui_scores_match_export_and_review_can_be_removed(tmp_path: Path) -> None:
    app = _app()
    _check_scores(app, DEMO_FILE.read_bytes(), tmp_path)
    assert len(app.tabs[0].dataframe[0].value) == 15
    assert len(app.tabs[1].dataframe[0].value) == 15
    assert any("Инструмент для ручной проверки. Решение всегда за аналитиком." in x.proto.body for x in app.get("html"))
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
    assert len(high_df) == 15
    assert any("из 7 (всего 100)" in c.value for c in app.tabs[0].caption)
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
    assert len(app.tabs[1].dataframe[0].value) == 15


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
    pd.testing.assert_series_equal(saved.loc[shown.index].risk_score, shown.risk_score)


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
    assert "Дальше в этом окне переводов нет." in app.tabs[2].markdown[0].value


def test_full_flow_from_middle_and_card_mark():
    app = _app()
    app.tabs[1].text_input[0].set_value("T000803").run()
    assert not app.exception
    assert any("Вклад сигналов" in h.proto.body and "Жар" in h.proto.body for h in app.tabs[1].get("html"))
    app.button(key="mark_card").click().run()
    assert not app.exception and len(app.session_state["marked"]) == 1
    assert app.tabs[1].dataframe[0].value.review.tolist() == ["✓"]
    assert any("Счетов на проверке: 1" in x.value for x in app.tabs[1].caption)
    app.radio(key="radius").set_value("Вся цепочка").run()
    assert not app.exception
    assert set(app.tabs[2].dataframe[0].value.transaction_id) == {
        "T000803", "T000804", "T000805", "T000806", "T000808", "T000809", "T000810",
    }
    assert "История переводов" in app.tabs[2].get("iframe")[0].proto.srcdoc
    app.button(key="mark_graph").click().run()
    assert not app.exception and not app.session_state["marked"]


def test_what_if_high_does_not_rescore():
    app = _app()
    before = app.tabs[1].dataframe[0].value.set_index("transaction_id").risk_score.copy()
    app.slider(key="high_limit").set_value(99).run()
    assert not app.exception and int(app.metric[0].value) == 0
    assert any("Сами баллы не пересчитываются" in c.value for c in app.caption)
    pd.testing.assert_series_equal(before, app.tabs[1].dataframe[0].value.set_index("transaction_id").risk_score)


def test_batch_review_and_csv(monkeypatch):
    # AppTest 1.51 не умеет выбирать строки canvas. Передаём только ответ таблицы.
    original = st.dataframe
    selection = []

    def pick(*args, **kwargs):
        event = original(*args, **kwargs)
        if kwargs.get("selection_mode") == "multi-row":
            return SimpleNamespace(selection=SimpleNamespace(rows=selection.copy()))
        return event

    monkeypatch.setattr(st, "dataframe", pick)
    app = _app()
    app.tabs[1].radio[0].set_value("Счета").run()
    accounts = app.tabs[1].dataframe[0].value.account_id.tolist()
    selection[:] = [2, 0, 1]
    app.run()
    assert any(f"Счёт {accounts[1]}" in x.proto.body for x in app.tabs[1].get("html"))
    app.button(key="batch_add").click().run()
    app.button(key="batch_add").click().run()
    assert not app.exception and app.session_state["marked"] == set(accounts[:3])
    assert app.tabs[1].dataframe[0].value.review.tolist()[:3] == ["✓"] * 3
    selection.clear()
    app.button(key="risk_next").click().run()
    marked = app.session_state["marked"]
    report = pd.read_csv(BytesIO(review_csv(app.session_state["analysis"], marked)))
    assert report["Счёт"].is_unique and set(report["Счёт"]) == set(accounts[:3])
    app.tabs[1].radio[0].set_value("На проверке").run()
    selection[:] = [0, 1]
    app.run()
    selection.clear()
    app.button(key="batch_remove").click().run()
    assert not app.exception and app.session_state["marked"] == {accounts[2]}


def test_filters_and_page_size():
    app = _app()
    app.selectbox(key="risk_level_1").set_value("Высокий 70+").run()
    app.selectbox(key="risk_size").set_value(25).run()
    app.button(key="risk_next").click().run()
    assert len(app.tabs[1].dataframe[0].value) == 25
    assert any("Стр. 2 из 4 (всего 100)" in x.value for x in app.tabs[1].caption)
    app.tabs[1].text_input[0].set_value("T000803").run()
    assert app.session_state["risk_page"] == 1
    assert app.tabs[1].dataframe[0].value.transaction_id.tolist() == ["T000803"]
    app.selectbox(key="data_size").set_value(50).run()
    app.button(key="data_next").click().run()
    assert len(app.tabs[0].dataframe[0].value) == 50
    assert app.session_state["data_page"] == 2
    assert app.session_state["risk_page"] == 1


def test_role_choices_protect_payers_and_deduplicate():
    from app import review_targets
    from core.score import analyze_transactions
    from tests.conftest import make_df

    for n in (7, 8):
        people = {f"payer{i}" for i in range(n)}
        data = [make_tx(str(i), f"2026-01-01 10:0{i}", name, "pool", 10000)
                for i, name in enumerate(sorted(people))]
        data.append(make_tx("out", "2026-01-01 10:20", "pool", "sink", 9000 * n))
        result = analyze_transactions(make_df(data))
        rows = result.transactions
        assert review_targets(result, rows, "Ключевой счёт") == {"pool"}
        assert review_targets(result, rows, "Отправитель") == people | {"pool"}
        assert review_targets(result, rows, "Получатель") == {"pool", "sink"}
        assert review_targets(result, rows, "Оба") == people | {"pool", "sink"}
        assert result.accounts.set_index("account_id").loc[list(people)].risk_score.lt(40).all()
    result = analyze_transactions(make_df([make_tx("x", "2026-01-01 11:00", "one", "two", 120)]))
    assert review_targets(result, result.transactions, "Ключевой счёт") == {"one"}
