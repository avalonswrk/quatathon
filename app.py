"""PRISM (Призма) — интерфейс анализа переводов."""

from __future__ import annotations

from dataclasses import replace
from html import escape

import pandas as pd
import streamlit as st
from streamlit.components.v1 import html

from core.config import ALERT_RULES, DEFAULT_CONFIG, NEAR_COLLECT, REQUIRED_COLUMNS, RULE_COLLECT_WITHDRAW
from core.flow import connected_ids
from core.graph import RISK_COLORS, account_histories, detect_communities, render_graph
from core.load import DataValidationError, DatasetSummary, load_transactions
from core.metrics import account_metrics
from core.rules import format_amount, format_dt, format_duration_minutes
from core.trail import BACKWARD, BOTH, FORWARD, MAX_ROWS, build_trail
from core.trail_graph import render_trail_graph
from core.score import AnalysisResult, analyze_transactions, reclassify
from export import DEMO_FILE, PROJECT_DIR, account_report_csv, results_csv, review_csv


def reset_demo() -> None:
    # Смена ключа очищает поле загрузки, в том числе после ошибочного файла.
    st.session_state.upload_number += 1


def header() -> tuple[str, DatasetSummary, AnalysisResult]:
    st.session_state.setdefault("upload_number", 0)
    demo = DEMO_FILE.read_bytes()
    with st.container(horizontal=True, vertical_alignment="center", key="masthead"):
        st.html("""
          <div class="brand">
            <strong>PRISM</strong>
            <span class="subtitle">Призма · Анализ переводов</span>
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
    st.html('<div class="notice">Инструмент для ручной проверки. Решение всегда за аналитиком.</div>')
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
        feedback.success(f"Загружено операций: {summary.transaction_count}. Окно можно закрыть.")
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
        state.metrics = {}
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
            <div>Общая сумма, ₸<b>{format_amount(summary.total_amount)}</b></div>
            <div>Операций с высоким риском<b>{format_amount(high)}</b></div>
          </div>
        </section>""")


def table_style(frame: pd.DataFrame):
    """Streamlit рисует ячейки на canvas, поэтому задаём их цвета через Styler."""
    if frame.size > pd.get_option("styler.render.max_elements"):
        return frame
    money = {key: format_amount for key in ("amount", "Оборот, ₸") if key in frame}
    return frame.style.format(money, precision=2).set_properties(**{
        "background-color": "#1E2024", "color": "#FFFCF6",
    })


def goto_page(key: str, page: int):
    st.session_state[key] = page


def page_size(section: str) -> int:
    return st.selectbox("Строк на странице", (15, 25, 50), format_func=lambda n: f"{n} строк",
                        label_visibility="collapsed", width=135, key=f"{section}_size")


def page_slice(frame: pd.DataFrame, section: str, size: int, filters: tuple):
    state = st.session_state
    page_key = f"{section}_page"
    scope = f"{section}_filters_used"
    signature = (state.revision, size, *filters)
    pages = max(1, (len(frame) + size - 1) // size)
    if state.get(scope) != signature or state.get(page_key, 1) > pages:
        state[page_key] = 1
        state[scope] = signature
    page = state[page_key]
    if not frame.empty:
        with st.container(horizontal=True, vertical_alignment="center", key=f"pager_{section}"):
            st.button("‹ Назад", key=f"{section}_prev", disabled=page == 1,
                      on_click=goto_page, args=(page_key, page - 1))
            st.caption(f"Стр. {page} из {pages} (всего {len(frame)})")
            st.button("Вперёд ›", key=f"{section}_next", disabled=page == pages,
                      on_click=goto_page, args=(page_key, page + 1))
    start = (page - 1) * size
    return frame.iloc[start:start + size]


def review_targets(analysis: AnalysisResult, rows: pd.DataFrame, role: str) -> set[str]:
    if "account_id" in rows:
        return set(rows.account_id)
    if role == "Оба":
        return set(rows.sender_account) | set(rows.receiver_account)
    if role == "Отправитель":
        return set(rows.sender_account)
    if role == "Получатель":
        return set(rows.receiver_account)

    # Для сбора выбираем только сборщика, даже если операция попала в другую цепочку.
    selected = set(rows.transaction_id)
    primary = {}
    collectors = {}
    for finding in analysis.findings:
        if finding.rule_id not in ALERT_RULES and not finding.is_near:
            continue
        target = collectors if finding.rule_id in {RULE_COLLECT_WITHDRAW, NEAR_COLLECT} else primary
        for tid in selected.intersection(finding.transaction_ids):
            target.setdefault(tid, set()).update(finding.primary_accounts)
    result = set()
    for row in rows.itertuples():
        tid = row.transaction_id
        result.update(collectors.get(tid) or primary.get(tid) or {row.sender_account})
    return result


def change_marks(accounts: set[str], add: bool):
    marked = st.session_state.marked
    if add:
        marked.update(accounts)
    else:
        marked.difference_update(accounts)


def batch_actions(analysis: AnalysisResult, rows: pd.DataFrame, mode: str):
    role = "Ключевой счёт"
    if mode == "Операции":
        role = st.selectbox("Кого отмечать", [role, "Отправитель", "Получатель", "Оба"], key="batch_role")
    accounts = review_targets(analysis, rows, role)
    with st.container(horizontal=True, key="batch_actions"):
        if mode != "На проверке":
            st.button(f"Отметить выбранные ({len(accounts)})", type="primary", key="batch_add",
                      on_click=change_marks, args=(accounts, True))
        st.button(f"Снять отметку ({len(accounts)})", key="batch_remove",
                  on_click=change_marks, args=(accounts, False))


def risk_list(analysis: AnalysisResult) -> tuple[pd.Series | None, bool]:
    rev = st.session_state.revision
    marked = st.session_state.marked
    st.subheader("По уровню риска", anchor=False)
    st.caption(f"Счетов на проверке: {len(marked)}")
    mode = st.radio(
        "Список", ["Операции", "Счета", "На проверке"],
        horizontal=True, label_visibility="collapsed", key=f"mode_{rev}",
    )
    by_tx = mode == "Операции"
    frame = analysis.transactions if by_tx else analysis.accounts
    field = "transaction_id" if by_tx else "account_id"
    if marked:
        st.download_button(
            "Скачать список на проверке", review_csv(analysis, marked),
            "review.csv", "text/csv", on_click="ignore", icon=":material/download:",
        )
    if mode == "На проверке":
        frame = frame[frame.account_id.isin(marked)]
        if frame.empty:
            st.info("Здесь появятся счета, которые вы отметите для проверки.")
            return None, by_tx
    query = st.text_input(
        "Поиск", placeholder="ID операции или счёт" if by_tx else "Номер счёта",
        icon=":material/search:", label_visibility="collapsed", key=f"search_{rev}_{mode}",
    ).strip()
    high = st.session_state.high_limit
    levels = {"Все": None, f"Высокий {high}+": "высокий",
              f"Средний 40–{high - 1}": "средний", "Низкий < 40": "низкий"}
    with st.container(horizontal=True, key="risk_filters"):
        level = st.selectbox("Уровень риска списка", levels.keys(), key=f"risk_level_{rev}",
                             label_visibility="collapsed")
        size = page_size("risk")
    if levels[level]:
        frame = frame[frame.risk_level == levels[level]]
    if query:
        columns = [field, "sender_account", "receiver_account"] if by_tx else [field]
        frame = frame.loc[pd.concat([
            frame[c].str.contains(query, case=False, regex=False) for c in columns
        ], axis=1).any(axis=1)]
    frame = page_slice(frame, "risk", size, (mode, query, level, high))
    if frame.empty:
        st.info("Совпадений нет. Измените запрос или уровень риска.")
        return None, by_tx

    table = frame[["risk_score", field]].copy()
    selected = (frame.sender_account.isin(marked) | frame.receiver_account.isin(marked)
                if by_tx else frame.account_id.isin(marked))
    if marked:
        table["review"] = selected.map({True: "✓", False: ""})
    table["reason"] = [
        rules[0] if rules else max(analysis.signals[tx_id].values, key=analysis.signals[tx_id].values.get)
        if score else "Нет признаков"
        for rules, tx_id, score in zip(frame.triggered_rules,
                                      frame.transaction_id if by_tx else frame.score_transaction_id,
                                      frame.risk_score)
    ]
    hint = st.empty()
    actions = st.empty()
    event = st.dataframe(
        table_style(table), hide_index=True, height=42 + 44 * len(table), row_height=44,
        column_config={
            "risk_score": st.column_config.NumberColumn("Скор", width=50),
            field: st.column_config.TextColumn("ID" if by_tx else "Счёт", width=85),
            "review": st.column_config.TextColumn("✓", width=34, help="Счёт отмечен для проверки"),
            "reason": st.column_config.TextColumn("Причина", width=106),
        },
        on_select="rerun", selection_mode="multi-row",
        key=f"risk_{rev}_{mode}_{query}_{level}_{size}_{st.session_state.risk_page}",
    )
    rows = event.selection.rows
    if rows:
        hint.caption(f"Выбрано строк: {len(rows)}. На кнопках указано число счетов.")
        with actions.container():
            batch_actions(analysis, frame.iloc[rows], mode)
    else:
        hint.caption(f"Строк: {len(table)}. Нажмите на строку для разбора.")
    return frame.iloc[rows[-1] if rows else 0], by_tx


def show_details(analysis: AnalysisResult, row: pd.Series, by_tx: bool) -> None:
    if by_tx:
        title = f"Операция {escape(row.transaction_id)}"
        extra = (f"{escape(row.sender_account)} → {escape(row.receiver_account)}"
                 f" · {format_amount(row.amount)} · {format_dt(row.timestamp)}")
    else:
        title = f"Счёт {escape(row.account_id)}"
        extra = (f"Операций: {row.tx_count} · Получено: {format_amount(row.total_in)}"
                 f" · Отправлено: {format_amount(row.total_out)}")
    rule = (row.main_rule if by_tx else row.score_rule) or "Без основного правила"
    anchor = "" if by_tx else f"Максимум по операции {escape(row.score_transaction_id)} · "
    tid = row.transaction_id if by_tx else row.score_transaction_id
    signals = analysis.signals[tid]
    flow = signals.flow
    tx = row if by_tx else analysis.transactions.loc[analysis.transactions.transaction_id.eq(tid)].iloc[0]
    typical = (f"Обычно переводит {format_amount(signals.typical)} ₸ (прошлых переводов: {signals.observations})"
               if signals.typical is not None else "Первый перевод отправителя в файле")
    if tx.sender_account == tx.receiver_account:
        typical = "Самоперевод исключён из истории"
    pause = (f"Поступления покрывают {format_amount(tx.amount * flow.covered)} ₸ ({flow.covered:.1%}). "
             f"Эти деньги лежали в среднем {flow.t_out:.1f} мин."
             if flow.t_out is not None else "Подходящих поступлений за 24 часа нет.")
    if flow.t_next is not None:
        pause += f" Дальше ушло {flow.forwarded:.1%} в среднем за {flow.t_next:.1f} мин."
    if flow.length > 1:
        pause += f" Операций в горячем пути: {flow.length}, до конца дошло {flow.retained:.1%}."
    parts = signals.contributions(row.helper_score)
    breakdown = " · ".join(
        f"{name} +{points:.1f}" for name, points in sorted(parts.items(), key=lambda p: -p[1])
    ) or "Нет дополнительных баллов"
    reasons = "".join(f"<li>{escape(text)}</li>" for text in row.reasons)
    score_class = "high" if row.risk_level == "высокий" else "medium" if row.risk_level == "средний" else "normal"
    st.html(f"""
       <div class="detail">
         <div class="heading">
           <strong>{title}</strong>
           <span class="score {score_class}">{row.risk_score} · {row.risk_level}</span>
         </div>
         <div class="meta">{extra}</div>
         <div class="calculation">{anchor}{escape(rule)} <b>{row.main_rule_score}</b>
            + сигналы <b>{row.helper_score}</b> = <b>{row.risk_score}</b></div>
         <div class="meta">Отправитель {escape(tx.sender_account)} · {typical}, сейчас {format_amount(tx.amount)} ₸.</div>
         <div class="meta">{pause}</div>
         <div class="calculation"><b>Вклад сигналов</b> · {breakdown}</div>
         <ul>{reasons or "<li>Основные правила не сработали.</li>"}</ul>
       </div>""")


def toggle_review(account: str) -> None:
    st.session_state.marked.symmetric_difference_update({account})


def graph_context(analysis: AnalysisResult) -> dict:
    return dict(account_scores=dict(zip(analysis.accounts.account_id, analysis.accounts.risk_score)),
                histories=account_histories(analysis.transactions))


def mark_button(account: str, key: str) -> None:
    marked = account in st.session_state.marked
    st.button(
        "Снять отметку" if marked else "Отметить для проверки",
        icon=":material/bookmark:" if marked else ":material/bookmark_add:",
        type="secondary" if marked else "primary", on_click=toggle_review, args=(account,), key=key,
    )


def _sync_party(source: str, target: str) -> None:
    st.session_state[target] = st.session_state[source]


def select_party(analysis: AnalysisResult, row: pd.Series, section: str) -> str:
    parties = {row.sender_account: "Отправитель", row.receiver_account: "Получатель"}
    if row.sender_account == row.receiver_account:
        parties = {row.sender_account: "Свой счёт"}
    priorities = sorted((f for f in analysis.findings if (f.is_main or f.is_near) and row.transaction_id in f.transaction_ids),
                        key=lambda f: (-f.score, f.rule_id))
    preferred = next((a for a in parties if priorities and a in priorities[0].primary_accounts),
                     row.sender_account)
    scores = analysis.accounts.set_index("account_id").risk_score
    suffix = f"_{st.session_state.revision}_{row.transaction_id}"
    key = section + suffix
    other = ("graph" if section == "card" else "card") + suffix
    return st.selectbox(
        "Счёт на графе" if section == "graph" else "Счёт для проверки",
        list(parties), index=list(parties).index(preferred),
        format_func=lambda a: f"{a} · {parties[a]} · скор {scores[a]}",
        key=key, on_change=_sync_party, args=(key, other),
    )


def graph_legend():
    labels = ("0–39", "40–69", "70–84", "85–99")
    legend = " &nbsp; ".join(f'<span class="dot" style="background:{color}"></span> {label}'
                             for color, label in zip(RISK_COLORS, labels))
    st.html(f'<div class="legend">{legend} · Выбранный счёт выделен обводкой</div>')


def show_graph(analysis: AnalysisResult, row: pd.Series, by_tx: bool, trail_mode: bool) -> None:
    main = [f for f in analysis.findings if f.is_main or f.is_near]
    if by_tx:
        options = [f for f in main if row.transaction_id in f.transaction_ids]
    else:
        options = [f for f in main if row.account_id in f.involved_accounts]
    options.sort(key=lambda f: (
        not by_tx and row.account_id not in f.primary_accounts, -f.score, f.rule_id,
    ))
    finding = options[0] if options else None
    if len(options) > 1 and not trail_mode:
        idx = st.selectbox(
            "Цепочка", range(len(options)),
            format_func=lambda i: f"{options[i].rule_name} · {options[i].transaction_ids[0]}",
        )
        finding = options[idx]

    with st.container(horizontal=True, vertical_alignment="bottom", key="actions"):
        account = select_party(analysis, row, "graph") if by_tx else row.account_id
        marked = account in st.session_state.marked
        mark_button(account, "mark_graph")
        download = st.empty()
    if marked:
        st.caption("Счёт в списке «На проверке». Отметка действует в текущей сессии для этого файла.")
    context = graph_context(analysis)
    if trail_mode:
        active = show_trail(analysis.transactions, account, row.transaction_id if by_tx else None, context)
    else:
        seed = row.transaction_id if by_tx else row.score_transaction_id
        if not by_tx and finding:
            related = analysis.transactions
            touches = related.sender_account.eq(account) | related.receiver_account.eq(account)
            ids = set(related.loc[touches, "transaction_id"])
            seed = next((tid for tid in finding.transaction_ids if tid in ids), seed)
        linked = connected_ids(analysis.flows, seed)
        anchors = finding.transaction_ids if finding else ()
        active = tuple(dict.fromkeys((*anchors, *linked))) if anchors or len(linked) > 1 else ()
    download.download_button(
        "Скачать отчёт по счёту", account_report_csv(analysis, account, active),
        "account_report.csv", "text/csv", on_click="ignore",
    )
    if trail_mode:
        show_metrics(analysis.transactions, account)
        return
    if finding and finding.rule_id in {RULE_COLLECT_WITHDRAW, NEAR_COLLECT}:
        in_collection = analysis.transactions.transaction_id.isin(finding.metadata["in_tx_ids"])
        if account in set(analysis.transactions.loc[in_collection, "sender_account"]):
            st.caption("За отправку денег сборщику риск счёта не повышается.")
    with st.container(horizontal=True, vertical_alignment="center"):
        views = ["1 шаг", "2 шага"]
        if active:
            views.append("Вся цепочка")
        view = st.radio("Радиус графа", views, horizontal=True, label_visibility="collapsed", key="radius")
        graph_legend()
    graph = render_graph(analysis.transactions, account, 2 if view == "2 шага" else 1, active,
                         chain_only=view == "Вся цепочка", theme=st.context.theme.type, **context)
    html(graph, height=430, scrolling=False)
    if active:
        with st.expander(f"Все операции цепочки · {len(active)}"):
            if finding:
                st.text(finding.reason)
            st.caption("Показаны операции правила и связи по FIFO от выбранного перевода. "
                       "Связь учитывается от 5% большей суммы. Нажмите на счёт на графе для просмотра истории.")
            chain = analysis.transactions.loc[analysis.transactions.transaction_id.isin(active)].sort_values(
                ["timestamp", "transaction_id"])
            transaction_table(chain)
    else:
        st.caption("Для выбранной строки основные правила не нашли цепочку.")
    show_metrics(analysis.transactions, account)


def data_tab(summary: DatasetSummary, analysis: AnalysisResult, filename: str) -> None:
    rev = st.session_state.revision
    tx = analysis.transactions
    st.subheader("Загруженные операции", anchor=False)
    st.caption(
        f"Отправителей: {format_amount(summary.sender_count)} · "
        f"Получателей: {format_amount(summary.receiver_count)} · "
        f"Счетов: {format_amount(summary.account_count)}"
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
        size = page_size("data")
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
    if query or level != "Все уровни":
        st.caption(f"Показано операций: {len(filtered)} из {len(tx)}.")
    filtered = page_slice(filtered, "data", size, (query, level))
    if filtered.empty:
        st.info("По выбранным условиям операций нет. Измените поиск или фильтр уровня риска.")
    else:
        transaction_table(filtered, paginated=True)
    st.download_button(
        f"Скачать {filename}",
        results_csv(tx),
        filename,
        "text/csv",
        on_click="ignore",
        icon=":material/download:",
        key=f"download_results_data_{rev}",
    )


def transaction_table(tx: pd.DataFrame, *, paginated: bool = False) -> None:
    labels = {
        "transaction_id": "Операция", "risk_score": "Скор", "sender_account": "Откуда",
        "receiver_account": "Куда", "amount": "Сумма", "timestamp": "Дата и время",
        "channel": "Канал", "city": "Город", "sender_account_age_days": "Возраст счёта, дней",
        "reasons_text": "Причины",
    }
    layout = {"row_height": 44, "height": 42 + 44 * len(tx)} if paginated else {}
    st.dataframe(table_style(tx[list(labels)]), column_config=labels, hide_index=True, width="stretch", **layout)


def explain_routine(tx: pd.DataFrame) -> None:
    # «Что если» также меняет границу высокого риска.
    high = st.session_state.get("high_limit", DEFAULT_CONFIG.high_risk_threshold)
    with st.expander("Почему не тревога"):
        st.markdown("**Массовые выплаты**")
        st.write("Переводы многим получателям могут быть зарплатой. Для транзита с дроблением "
                 "нужны крупный приход и от 2 до 6 переводов на 85–100% этой суммы за час.")
        batches = tx.groupby(["sender_account", tx.timestamp.dt.floor("h")]).agg(
            people=("receiver_account", "nunique"), peak=("risk_score", "max"))
        typical = batches[(batches.people > DEFAULT_CONFIG.split_transit_max_out_count)
                          & (batches.peak < high)]
        if not typical.empty:
            key = typical.people.idxmax()
            batch = typical.loc[key]
            st.text(f"Пример · {key[0]} · {format_dt(key[1])}–{(key[1] + pd.Timedelta(hours=1)):%H:%M}"
                    f" · получателей {batch.people} · максимальный скор {batch.peak}.")
        st.markdown("**Покупки в магазинах**")
        st.write("Магазин может получать десятки платежей от разных покупателей. При 10 и более "
                 "плательщиках «Резкий выброс суммы» отключён для этого получателя. "
                 "Остальные правила проверяются отдельно.")
        sellers = tx.groupby("receiver_account").agg(
            people=("sender_account", "nunique"), peak=("risk_score", "max"))
        typical = sellers[(sellers.people >= DEFAULT_CONFIG.spike_payer_limit)
                          & (sellers.peak < high)]
        if not typical.empty:
            account = typical.people.idxmax()
            st.text(f"Пример · {account} · плательщиков {typical.at[account, 'people']} · "
                    f"максимальный скор поступлений {typical.at[account, 'peak']}.")
        st.caption("В файле нет назначения платежей, поэтому это ориентиры.")


def show_metrics(tx: pd.DataFrame, account: str) -> None:
    with st.expander("Показатели счёта"):
        st.text(f"Счёт {account} · по всему файлу")
        cache = st.session_state.metrics
        if account not in cache:
            cache[account] = account_metrics(tx, account)
        m = cache[account]
        delay = "мало данных" if m.pause_minutes is None else f"{m.pause_minutes:.2f} мин"
        cv = "мало данных" if m.pause_cv is None else f"{m.pause_cv:.3f}"
        st.caption("Справочные метрики (на балл не влияют).")
        st.markdown(f"**PTR · {m.ptr:.1%}** — доля быстрых исходящих за первый час "
                    "относительно всех поступлений, максимум 100%.")
        st.markdown(f"**Пауза Δt · {delay}** — типичное время от последнего прихода "
                    "до быстрого исходящего перевода.")
        st.markdown(f"**RushIndex · {m.rush_index:.3f}** — объединяет долю быстрого вывода, "
                    f"короткие паузы и число разных отправителей ({m.d_in}).")
        st.markdown(f"**CV пауз · {cv}** — чем меньше число, тем равномернее идут исходящие переводы.")
        st.markdown(f"**Betweenness · {m.betweenness:.5f}** — показывает, как часто счёт "
                    "находится на кратчайших путях между другими счетами.")


def show_trail(tx: pd.DataFrame, account: str, transaction_id: str | None, context: dict) -> tuple[str, ...]:
    st.subheader("Предполагаемый след денег (по времени и сумме)", anchor=False)
    if transaction_id is None:
        related = tx[(tx.sender_account == account) | (tx.receiver_account == account)]
        labels = {r.transaction_id: f"{r.transaction_id} · {format_dt(r.timestamp)} · "
                  f"{r.sender_account} → {r.receiver_account} · {format_amount(r.amount)} ₸"
                  for r in related.itertuples()}
        transaction_id = st.selectbox("Стартовая операция счёта", list(labels),
                                      format_func=labels.get)
    else:
        st.text(f"Стартовая операция · {transaction_id}")
    with st.container(horizontal=True, vertical_alignment="bottom", key="trail_controls"):
        direction = st.selectbox("Направление", [BOTH, FORWARD, BACKWARD], key="direction")
        windows = {60: "60 мин", 1440: "24 ч", 2880: "48 ч"}
        window = st.selectbox("Окно на шаг", list(windows), format_func=windows.get)
        depth = st.selectbox("Глубина", range(1, 6), index=4)
    trail = build_trail(tx, transaction_id, direction, depth, window)
    rows = trail.rows
    if not rows:
        st.info("Перевод самому себе исключён из следа. Выберите другую операцию.")
        return ()
    if trail.truncated:
        st.warning(f"След ограничен {MAX_ROWS} операциями. Итоги рассчитаны по показанным ветвям.")
    start = rows[0]
    st.html(f"""
        <div class="trail-totals">
            <div>Вошло в цепочку<b>{format_amount(trail.entered)} ₸</b></div>
            <div>Дошло до конца<b>{format_amount(trail.reached)} ₸</b></div>
        </div>""")
    first = [r for r in rows if r.step == 1]
    if first:
        elapsed = max(r.pause_minutes for r in first)
        delay = format_duration_minutes(elapsed) if elapsed >= 1 else f"{elapsed * 60:.1f} с"
        st.write(f"Из {format_amount(start.amount)} ₸ за {delay} отправлено "
                 f"{format_amount(trail.forwarded)} ₸ ({trail.forwarded / start.amount:.1%}). "
                 f"Счетов на первом шаге: {len({r.receiver for r in first})}.")
    elif direction != BACKWARD:
        st.write(f"Старт: {format_amount(start.amount)} ₸. Дальше в этом окне переводов нет.")
    if any(r.step < 0 for r in rows):
        st.caption("При поиске назад поступления показаны целиком. Они могут превышать стартовую сумму.")
    elif direction == BACKWARD:
        st.info("Предшествующих поступлений в выбранном окне нет.")
    st.caption("Здесь поиск по времени и сумме от 5% каждого шага. В итогах только входы и концы ветвей. "
               "Для связей по очереди поступлений откройте «Схема» → «Вся цепочка». "
               "Маршрут собран по времени и суммам — это одна из версий.")
    count = len(rows)
    if count > 1:
        count = st.slider("Проиграть след", 1, count, count,
                          key=f"play_{st.session_state.revision}_{transaction_id}_{direction}_{window}_{depth}")
    graph_legend()
    html(render_trail_graph(rows, count, theme=st.context.theme.type, account=account, **context),
         height=480 if len(rows) > 1 else 240, scrolling=False)
    st.markdown("**Хронология переводов**")
    st.dataframe(table_style(trail.frame()), hide_index=True, width="stretch")
    st.download_button("Скачать след", trail.csv(), "money_trail.csv",
                       "text/csv", on_click="ignore", icon=":material/download:")
    return tuple(r.transaction_id for r in rows)


def reset_thresholds():
    for key in ("transit_limit", "withdraw_percent", "high_limit", "series_count", "scenario_result", "scenario_config"):
        st.session_state.pop(key, None)


def scenario(base: AnalysisResult):
    default = DEFAULT_CONFIG
    with st.expander("Что если: настройка порогов"):
        left, right = st.columns(2)
        high = right.slider(
            "Высокий риск от", default.medium_risk_threshold + 1, default.score_max,
            default.high_risk_threshold, key="high_limit")
        right.caption("Порог меняет только счётчик тревог и цвета уровней. Сами баллы не пересчитываются.")
        config = replace(
            default,
            transit_min_incoming_amount=left.slider(
                "Транзит от, ₸", 10_000, 1_000_000, int(default.transit_min_incoming_amount),
                10_000, key="transit_limit"),
            collect_withdraw_min_out_ratio=left.slider(
                "Доля вывода, %", 10, 100, round(default.collect_withdraw_min_out_ratio * 100),
                key="withdraw_percent") / 100,
            high_risk_threshold=high,
            structuring_min_count=right.slider(
                "Переводов ниже порога от", 2, 12, default.structuring_min_count, key="series_count"),
        )
        st.button("Сбросить пороги", on_click=reset_thresholds)
        changed = config != default
        rules = replace(config, high_risk_threshold=default.high_risk_threshold)
        state = st.session_state
        result = base
        if rules != default:
            # Сохраняем только последний вариант правил в сессии текущего файла.
            if state.get("scenario_config") != rules:
                state.scenario_result = analyze_transactions(base.transactions[list(REQUIRED_COLUMNS)], config=rules)
                state.scenario_config = rules
            result = state.scenario_result
        if config.high_risk_threshold != default.high_risk_threshold:
            result = reclassify(result, config)

        def high_ids(data):
            tx = data.transactions
            return set(tx.loc[tx.risk_level == "высокий", "transaction_id"])

        before, after = high_ids(base), high_ids(result)
        st.metric(f"Операций с высоким риском ({config.high_risk_threshold}+)", len(after),
                  delta=len(after) - len(before))
        st.caption(f"Добавлено {len(after - before)} · исключено {len(before - after)}")

    return result, "results_what_if.csv" if changed else "results.csv"


def communities(analysis):
    tx = analysis.transactions
    with st.expander("Сообщества счетов"):
        st.caption("Группы от трёх счетов по связям высокого риска. Оборот учитывает только переводы внутри группы.")
        groups = detect_communities(tx[tx.risk_level == "высокий"])
        if not groups:
            st.caption("Группы не найдены.")
            return
        table = [{"Счетов": len(g["accounts"]), "Операций": g["count"],
                  "Оборот, ₸": g["total"], "Макс. скор": g["max_score"],
                  "Счета": ", ".join(g["accounts"])} for g in groups]
        selection = st.dataframe(table_style(pd.DataFrame(table)), hide_index=True, on_select="rerun",
                                 selection_mode="single-row", width="stretch")
        st.caption("Выберите строку, чтобы открыть граф группы.")
        if selection.selection.rows and selection.selection.rows[0] < len(groups):
            group = groups[selection.selection.rows[0]]["accounts"]
            mask = tx.sender_account.isin(group) & tx.receiver_account.isin(group)
            ids = tuple(tx.loc[mask & tx.risk_level.eq("высокий"), "transaction_id"])
            html(render_graph(tx, group[0], highlight_ids=ids, chain_only=True,
                              theme=st.context.theme.type, **graph_context(analysis)), height=430, scrolling=False)


def main() -> None:
    st.set_page_config(page_title="PRISM (Призма) · Анализ переводов", layout="wide")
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
                st.warning("Пороги изменены для всех вкладок этой сессии. Файл выгрузки: results_what_if.csv.")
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
                    show_details(analysis, row, by_tx)
                    account = select_party(analysis, row, "card") if by_tx else row.account_id
                    mark_button(account, "mark_card")
                    st.caption("Откройте «Граф» → «След денег», чтобы проследить движение суммы "
                               "от выбранной операции или счёта.")
            explain_routine(analysis.transactions)
    with tab_data:
        with st.container(border=True, key="dataset"):
            data_tab(summary, analysis, filename)
    with tab_graph:
        if row is not None:
            with st.container(border=True, key="graph_panel"):
                mode = st.radio(
                    "Вид графа", ["Схема", "След денег"], horizontal=True,
                    label_visibility="collapsed", key="graph_mode",
                )
                st.caption("«Схема» строит связи по очередям FIFO (один приход тратится один раз, окно 24 ч). "
                           "«След денег» ищет маршруты по времени и сумме в выбранном окне.")
                if mode != "След денег":
                    show_details(analysis, row, by_tx)
                show_graph(analysis, row, by_tx, mode == "След денег")
        else:
            st.info("Выберите операцию или счёт во вкладке «Риски», чтобы построить граф.")

        communities(analysis)


if __name__ == "__main__":
    main()
