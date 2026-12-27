"""TRACE Lite — локальный интерфейс анализа переводов."""

from __future__ import annotations

from dataclasses import replace
from html import escape

import pandas as pd
import streamlit as st
from streamlit.components.v1 import html

from core.config import DEFAULT_CONFIG, REQUIRED_COLUMNS, RULE_COLLECT_WITHDRAW
from core.graph import detect_communities, render_graph
from core.load import DataValidationError, DatasetSummary, load_transactions
from core.rules import format_amount, format_dt
from core.score import AnalysisResult, analyze_transactions
from export import DEMO_FILE, PROJECT_DIR, account_report_csv, results_csv


def reset_demo() -> None:
    # Смена ключа очищает поле загрузки, в том числе после ошибочного файла.
    st.session_state.upload_number += 1


def header() -> tuple[str, DatasetSummary, AnalysisResult]:
    st.session_state.setdefault("upload_number", 0)
    demo = DEMO_FILE.read_bytes()
    with st.container(horizontal=True, vertical_alignment="center", key="masthead"):
        st.html("""
          <div class="brand">
            <strong>TRACE <span>Lite</span></strong>
            <span class="subtitle">Анализ переводов</span>
          </div>""")
        st.button("Демо-данные", on_click=reset_demo, icon=":material/dataset:")
        with st.popover("Загрузить CSV", type="primary", icon=":material/upload_file:"):
            st.caption("Файл обрабатывается на сервере приложения. Для демо используйте "
                       "только вымышленные или обезличенные данные.")
            upload = st.file_uploader(
                "Выберите файл CSV в кодировке UTF-8",
                key=f"upload_{st.session_state.upload_number}",
            )
            feedback = st.empty()
            st.caption("Разделитель — запятая. Обязательные колонки")
            st.code(", ".join(REQUIRED_COLUMNS), language=None, wrap_lines=True)
            st.download_button("Скачать пример CSV", demo,
                               "transactions.csv", "text/csv", on_click="ignore")
    st.html('<div class="notice">Скор — подсказка, а не обвинение</div>')
    try:
        name, data = "Демо-данные", demo
        if upload is not None:
            if not upload.name.lower().endswith(".csv"):
                raise DataValidationError("Сохраните таблицу как CSV в UTF-8 с расширением .csv.")
            name, data = upload.name, upload.getvalue()
        summary, analysis = read_data(name, data)
    except DataValidationError as exc:
        with feedback.container():
            st.error("Проверьте файл")
            st.text(str(exc))
        raise
    if upload is not None:
        feedback.success(f"Загружено операций — {summary.transaction_count}. Можно закрыть это окно.")
    return name, summary, analysis


def read_data(name: str, data: bytes) -> tuple[DatasetSummary, AnalysisResult]:
    # Данные и отметки принадлежат только текущей сессии браузера.
    state = st.session_state
    if state.get("source") != (name, data):
        loaded = load_transactions(data)
        reset_thresholds()
        state.analysis = analyze_transactions(loaded.df)
        state.source = (name, data)
        state.summary = loaded.summary
        state.messages = loaded.warnings
        state.marked = set()
        state.revision = state.get("revision", 0) + 1
    for message in state.messages:
        st.warning(message)
    return state.summary, state.analysis


def overview(name: str, summary: DatasetSummary, tx: pd.DataFrame) -> None:
    high = int((tx.risk_level == "высокий").sum())
    st.html(f"""
        <section class="overview">
          <div class="source">{escape(name)} <span>·</span>
            {summary.date_min:%d.%m.%Y} – {summary.date_max:%d.%m.%Y}</div>
          <div class="stats">
            <div>Операций<b>{format_amount(summary.transaction_count)}</b></div>
            <div>Счетов<b>{format_amount(summary.account_count)}</b></div>
            <div>Общая сумма<b>{format_amount(summary.total_amount)}</b></div>
            <div>Операций с высоким риском<b>{format_amount(high)}</b></div>
          </div>
        </section>""")


def risk_list(analysis: AnalysisResult) -> tuple[pd.Series | None, bool]:
    rev = st.session_state.revision
    marked = st.session_state.marked
    st.subheader("По уровню риска", anchor=False)
    mode = st.radio(
        "Список", ["Операции", "Счета", "На проверке"],
        horizontal=True, label_visibility="collapsed", key=f"mode_{rev}",
    )
    by_tx = mode == "Операции"
    frame = analysis.transactions if by_tx else analysis.accounts
    field = "transaction_id" if by_tx else "account_id"
    if mode == "На проверке":
        frame = frame[frame.account_id.isin(marked)]
        if frame.empty:
            st.info("Здесь появятся счета, которые вы отметите для проверки.")
            return None, by_tx
    query = st.text_input(
        "Поиск", placeholder="ID операции или счёт" if by_tx else "Номер счёта",
        icon=":material/search:", label_visibility="collapsed", key=f"search_{rev}_{mode}",
    ).strip()
    if query:
        columns = [field, "sender_account", "receiver_account"] if by_tx else [field]
        frame = frame.loc[pd.concat([
            frame[c].str.contains(query, case=False, regex=False) for c in columns
        ], axis=1).any(axis=1)]
    if frame.empty:
        st.info("Совпадений нет. Измените запрос или очистите поиск.")
        return None, by_tx

    table = frame[["risk_score", field]].copy()
    table["reason"] = frame.triggered_rules.map(lambda rules: rules[0] if rules else "Нет признаков")
    st.caption(f"Строк — {len(table)}. Выберите строку для разбора.")
    event = st.dataframe(
        table, hide_index=True, height=min(397, 39 + 44 * len(table)), row_height=44,
        column_config={
            "risk_score": st.column_config.NumberColumn("Скор", width=57),
            field: st.column_config.TextColumn("Операция" if by_tx else "Счёт", width=101),
            "reason": st.column_config.TextColumn("Причина"),
        },
        on_select="rerun", selection_mode="single-row",
        key=f"risk_{rev}_{mode}_{query}_{len(table)}",
    )
    rows = event.selection.rows
    return frame.iloc[rows[0] if rows else 0], by_tx


def show_details(row: pd.Series, by_tx: bool) -> None:
    if by_tx:
        title = f"Операция {escape(row.transaction_id)}"
        extra = (f"{escape(row.sender_account)} → {escape(row.receiver_account)}"
                 f" · {format_amount(row.amount)} · {format_dt(row.timestamp)}")
    else:
        title = f"Счёт {escape(row.account_id)}"
        extra = (f"Операций — {row.tx_count} · Получено {format_amount(row.total_in)}"
                 f" · Отправлено {format_amount(row.total_out)}")
    reasons = "".join(f"<li>{escape(text)}</li>" for text in row.reasons)
    score_class = "high" if row.risk_level == "высокий" else "normal"
    st.html(f"""
       <div class="detail">
         <div class="heading">
           <strong>{title}</strong>
           <span class="score {score_class}">{row.risk_score} · {row.risk_level}</span>
         </div>
         <div class="meta">{extra}</div>
         <ul>{reasons or "<li>Правила риска не сработали.</li>"}</ul>
       </div>""")


def toggle_review(account: str) -> None:
    st.session_state.marked.symmetric_difference_update({account})


def show_graph(analysis: AnalysisResult, row: pd.Series, by_tx: bool) -> None:
    main = [f for f in analysis.findings if f.is_main]
    if by_tx:
        options = [f for f in main if row.transaction_id in f.transaction_ids]
    else:
        options = [f for f in main if row.account_id in f.involved_accounts]
    options.sort(key=lambda f: (
        not by_tx and row.account_id not in f.primary_accounts, -f.score, f.rule_id,
    ))
    finding = options[0] if options else None
    if len(options) > 1:
        idx = st.selectbox(
            "Цепочка", range(len(options)),
            format_func=lambda i: f"{options[i].rule_name} · {options[i].transaction_ids[0]}",
        )
        finding = options[idx]

    with st.container(horizontal=True, vertical_alignment="bottom", key="actions"):
        if by_tx:
            accounts = analysis.accounts.set_index("account_id")
            parties = {row.sender_account: "Отправитель", row.receiver_account: "Получатель"}
            if row.sender_account == row.receiver_account:
                parties = {row.sender_account: "Свой счёт"}
            preferred = next((a for a in parties if finding and a in finding.primary_accounts),
                             row.sender_account)
            account = st.selectbox(
                "Счёт на графе", list(parties), index=list(parties).index(preferred),
                format_func=lambda a: f"{a} · {parties[a]} · скор {accounts.at[a, 'risk_score']}",
                key=f"party_{st.session_state.revision}_{row.transaction_id}",
            )
        else:
            account = row.account_id
            st.markdown("**Связи счёта**")
        marked = account in st.session_state.marked
        st.button(
            "Снять отметку" if marked else "Отметить для проверки",
            icon=":material/bookmark:" if marked else ":material/bookmark_add:",
            type="secondary" if marked else "primary", on_click=toggle_review, args=(account,),
        )
        st.download_button(
            "Скачать отчёт по счёту",
            account_report_csv(analysis, account, finding.transaction_ids if finding else ()),
            "account_report.csv", "text/csv", on_click="ignore",
        )
    if marked:
        st.caption("Счёт в списке «На проверке». Отметка действует в текущей сессии для этого файла.")
    if finding and finding.rule_id == RULE_COLLECT_WITHDRAW:
        in_collection = analysis.transactions.transaction_id.isin(finding.metadata["in_tx_ids"])
        if account in set(analysis.transactions.loc[in_collection, "sender_account"]):
            st.caption("За отправку денег сборщику риск счёта не повышается.")
    with st.container(horizontal=True, vertical_alignment="center"):
        views = ["1 шаг", "2 шага"]
        if finding:
            views.append("Вся цепочка")
        view = st.radio("Радиус графа", views, horizontal=True, label_visibility="collapsed")
        legend = '<span class="chain">●</span> Цепочка' if finding else ""
        st.html(f'<div class="legend"><span>●</span> Выбранный счёт &nbsp; {legend}</div>')
    active = finding.transaction_ids if finding else ()
    graph = render_graph(analysis.transactions, account, 2 if view == "2 шага" else 1, active,
                         chain_only=view == "Вся цепочка")
    html(graph, height=430, scrolling=False)
    if finding:
        with st.expander(f"Все операции цепочки · {len(active)}"):
            st.text(finding.reason)
            chain = analysis.transactions.set_index("transaction_id").loc[list(active)].reset_index()
            transaction_table(chain)
    else:
        st.caption("Для выбранной строки основные правила не нашли цепочку.")


def data_tab(summary: DatasetSummary, analysis: AnalysisResult, filename: str) -> None:
    rev = st.session_state.revision
    tx = analysis.transactions
    st.subheader("Загруженные операции", anchor=False)
    st.caption(
        f"Отправителей — {format_amount(summary.sender_count)} · "
        f"Получателей — {format_amount(summary.receiver_count)} · "
        f"Уникальных счетов — {format_amount(summary.account_count)}"
    )
    with st.container(horizontal=True, vertical_alignment="center", key="data_filters"):
        query = st.text_input(
            "Поиск по таблице",
            placeholder="ID, счёт, город или канал",
            icon=":material/search:",
            label_visibility="collapsed",
            key=f"data_search_{rev}",
        ).strip()
        level = st.selectbox(
            "Уровень риска",
            ["Все уровни", "высокий", "средний", "низкий"],
            label_visibility="collapsed",
            key=f"data_level_{rev}",
        )
    filtered = tx
    if level != "Все уровни":
        filtered = filtered[filtered["risk_level"] == level]
    if query:
        search_cols = ["transaction_id", "sender_account", "receiver_account", "city", "channel"]
        filtered = filtered.loc[
            pd.concat(
                [filtered[c].astype(str).str.contains(query, case=False, regex=False) for c in search_cols],
                axis=1,
            ).any(axis=1)
        ]
    st.caption(f"Показано операций: {len(filtered)} из {len(tx)}.")
    if filtered.empty:
        st.info("По выбранным условиям операций нет. Измените поиск или фильтр уровня риска.")
    else:
        transaction_table(filtered)
    st.download_button(
        f"Скачать {filename}",
        results_csv(tx),
        filename,
        "text/csv",
        on_click="ignore",
        icon=":material/download:",
        key=f"download_results_data_{rev}",
    )


def transaction_table(tx: pd.DataFrame) -> None:
    labels = {
        "transaction_id": "Операция", "risk_score": "Скор", "sender_account": "Откуда",
        "receiver_account": "Куда", "amount": "Сумма", "timestamp": "Дата и время",
        "channel": "Канал", "city": "Город", "sender_account_age_days": "Возраст счёта, дней",
        "reasons_text": "Причины",
    }
    st.dataframe(tx[list(labels)], column_config=labels, hide_index=True, width="stretch")


def reset_thresholds():
    for key in ("transit_limit", "withdraw_percent", "high_limit", "series_count"):
        st.session_state.pop(key, None)


def scenario(base: AnalysisResult):
    default = DEFAULT_CONFIG
    with st.expander("Что если: настройка порогов"):
        left, right = st.columns(2)
        config = replace(
            default,
            transit_min_incoming_amount=left.slider(
                "Транзит от, ₸", 10_000, 1_000_000, int(default.transit_min_incoming_amount),
                10_000, key="transit_limit"),
            collect_withdraw_min_out_ratio=left.slider(
                "Доля вывода, %", 10, 100, round(default.collect_withdraw_min_out_ratio * 100),
                key="withdraw_percent") / 100,
            high_risk_threshold=right.slider(
                "Высокий риск от", default.medium_risk_threshold + 1, default.score_max,
                default.high_risk_threshold, key="high_limit"),
            structuring_min_count=right.slider(
                "Переводов ниже порога от", 2, 12, default.structuring_min_count, key="series_count"),
        )
        st.button("Сбросить пороги", on_click=reset_thresholds)
        changed = config != default
        result = analyze_transactions(base.transactions[list(REQUIRED_COLUMNS)], config=config) if changed else base

        def high_ids(data):
            tx = data.transactions
            return set(tx.loc[tx.risk_level == "высокий", "transaction_id"])

        before, after = high_ids(base), high_ids(result)
        st.metric(f"Операций с высоким риском ({config.high_risk_threshold}+)", len(after),
                  delta=len(after) - len(before))
        st.caption(f"Добавлено {len(after - before)} · исключено {len(before - after)}")

    return result, "results_what_if.csv" if changed else "results.csv"


def communities(tx):
    with st.expander("Сообщества счетов"):
        st.caption("Группы от трёх счетов по связям высокого риска. Оборот учитывает только переводы внутри группы.")
        groups = detect_communities(tx[tx.risk_level == "высокий"])
        if not groups:
            st.caption("Группы не найдены.")
            return
        table = [{"Счетов": len(g["accounts"]), "Операций": g["count"],
                  "Оборот, ₸": g["total"], "Макс. скор": g["max_score"],
                  "Счета": ", ".join(g["accounts"])} for g in groups]
        selection = st.dataframe(table, hide_index=True, on_select="rerun",
                                 selection_mode="single-row", width="stretch")
        st.caption("Выберите строку, чтобы открыть граф группы.")
        if selection.selection.rows and selection.selection.rows[0] < len(groups):
            group = groups[selection.selection.rows[0]]["accounts"]
            mask = tx.sender_account.isin(group) & tx.receiver_account.isin(group)
            ids = tuple(tx.loc[mask & tx.risk_level.eq("высокий"), "transaction_id"])
            html(render_graph(tx, group[0], highlight_ids=ids, chain_only=True), height=430)


def main() -> None:
    st.set_page_config(page_title="TRACE Lite · Анализ переводов", layout="wide")
    st.html(PROJECT_DIR / "style.css")
    try:
        name, summary, analysis = header()
    except DataValidationError as exc:
        st.error("Не удалось загрузить данные. Проверьте файл или откройте демо-данные.")
        st.text(str(exc))
        return
    summary_slot = st.container()
    tab_data, tab_risks, tab_graph = st.tabs(["Данные", "Риски", "Граф"])
    with tab_risks:
        analysis, filename = scenario(analysis)
        with summary_slot:
            overview(name, summary, analysis.transactions)
            if filename != "results.csv":
                st.warning("Пороги изменены для всех вкладок этой сессии. Выгрузка — results_what_if.csv.")
        left, right = st.columns([1, 1.35], gap="medium")
        with left:
            with st.container(border=True, key="ranking"):
                row, by_tx = risk_list(analysis)
            st.download_button(
                f"Скачать {filename}", results_csv(analysis.transactions),
                filename, "text/csv", on_click="ignore", icon=":material/download:",
                width="stretch", key=f"download_results_risks_{st.session_state.revision}",
            )
        with right:
            if row is not None:
                with st.container(border=True, key="review"):
                    show_details(row, by_tx)
                    st.caption("Связи и цепочку выбранной строки откройте во вкладке «Граф».")
    with tab_data:
        with st.container(border=True, key="dataset"):
            data_tab(summary, analysis, filename)
    with tab_graph:
        if row is not None:
            with st.container(border=True, key="graph_panel"):
                show_details(row, by_tx)
                show_graph(analysis, row, by_tx)
        else:
            st.info("Выберите операцию или счёт во вкладке «Риски», чтобы построить граф.")

        communities(analysis.transactions)


if __name__ == "__main__":
    main()
