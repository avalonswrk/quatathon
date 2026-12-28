"""Расчёт риск-скора (0–100) и человекочитаемых причин для транзакций и счетов."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import pandas as pd

from core.config import (
    AMOUNT_BASED_RULES,
    DEFAULT_CONFIG,
    RULE_AMOUNT_ANOMALY,
    RISK_LEVEL_HIGH,
    RISK_LEVEL_LOW,
    RISK_LEVEL_MEDIUM,
    RULE_COLLECT_WITHDRAW,
    RULE_LABELS,
    RulesConfig,
)
from core.rules import RuleFinding, run_all_rules


@dataclass(frozen=True)
class AnalysisResult:
    """Полный результат анализа: оценки транзакций, оценки счетов и находки правил."""

    transactions: pd.DataFrame
    accounts: pd.DataFrame
    findings: list[RuleFinding]


def classify_risk_level(score: int, config: RulesConfig = DEFAULT_CONFIG) -> str:
    """Переводит числовой риск-скор в уровень риска."""
    if score >= config.high_risk_threshold:
        return RISK_LEVEL_HIGH
    if score >= config.medium_risk_threshold:
        return RISK_LEVEL_MEDIUM
    return RISK_LEVEL_LOW


def _pick_reasons(findings: list[RuleFinding], max_reasons: int) -> list[str]:
    unique_reasons: list[str] = []
    seen: set[str] = set()
    for finding in findings:
        text = finding.reason.strip()
        if text and text not in seen:
            seen.add(text)
            unique_reasons.append(text)
        if len(unique_reasons) >= max_reasons:
            break
    return unique_reasons


def _score_transaction_findings(
    tx_findings: list[RuleFinding],
    config: RulesConfig,
) -> tuple[int, str, str, int, int, list[str], list[str]]:
    if not tx_findings:
        return 0, RISK_LEVEL_LOW, "", 0, 0, [], []

    main_findings = [f for f in tx_findings if f.is_main]
    helper_findings = [f for f in tx_findings if not f.is_main]

    # По каждому вспомогательному правилу берём максимум (защита от двойного начисления).
    helper_by_rule: dict[str, int] = {}
    for f in helper_findings:
        prev = helper_by_rule.get(f.rule_id, 0)
        if f.score > prev:
            helper_by_rule[f.rule_id] = f.score
    # Сравниваем варианты с допустимыми для каждого правила надбавками.
    # Уже найденная схема сохраняет свой балл, а сумма не учитывается дважды.
    anomaly = helper_by_rule.get(RULE_AMOUNT_ANOMALY, 0)

    def priority(f: RuleFinding):
        bonus = 0 if f.rule_id in AMOUNT_BASED_RULES else anomaly
        return (-(f.score + bonus), -f.score, f.rule_id)

    top_main = min(main_findings, key=priority, default=None)
    main_score = top_main.score if top_main else 0
    if top_main and top_main.rule_id in AMOUNT_BASED_RULES:
        helper_by_rule.pop(RULE_AMOUNT_ANOMALY, None)
        tx_findings = [f for f in tx_findings if f.rule_id != RULE_AMOUNT_ANOMALY]
    helper_score = sum(helper_by_rule.values())

    raw_score = main_score + helper_score

    # Гарантия инварианта: возраст счёта, ночь или аномалия суммы без основного
    # поведенческого правила не могут дать высокий риск (70+).
    if not main_findings:
        raw_score = min(raw_score, config.high_risk_threshold - 1)

    score = max(config.score_min, min(config.score_max, int(raw_score)))
    level = classify_risk_level(score, config)

    ordered = sorted(
        tx_findings,
        key=lambda f: (not f.is_main, f is not top_main, -f.score, f.rule_id, f.reason),
    )
    main_rule = top_main.rule_name if top_main else ""

    triggered_rules = list(dict.fromkeys(f.rule_name for f in ordered))
    reasons = _pick_reasons(ordered, config.max_reasons)
    return score, level, main_rule, main_score, helper_score, triggered_rules, reasons


def _build_account_scores(
    scored_tx: pd.DataFrame,
    findings_by_tx: dict[str, list[RuleFinding]],
    config: RulesConfig,
) -> pd.DataFrame:
    tx_count: dict[str, int] = defaultdict(int)
    in_count: dict[str, int] = defaultdict(int)
    out_count: dict[str, int] = defaultdict(int)
    total_in: dict[str, float] = defaultdict(float)
    total_out: dict[str, float] = defaultdict(float)
    max_score: dict[str, int] = defaultdict(int)
    best_breakdown: dict[str, tuple[str, str, int, int]] = {}
    flagged_tx_count: dict[str, int] = defaultdict(int)
    acc_findings: dict[str, list[RuleFinding]] = defaultdict(list)
    acc_finding_keys: dict[str, set[tuple[str, tuple[str, ...]]]] = defaultdict(set)

    amount_based_names = {RULE_LABELS[r] for r in AMOUNT_BASED_RULES}
    for row in scored_tx.itertuples(index=False):
        tx_id = str(row.transaction_id)
        sender = str(row.sender_account)
        receiver = str(row.receiver_account)
        amount = float(row.amount)
        score = int(row.risk_score)
        tx_findings = findings_by_tx.get(tx_id, [])

        out_count[sender] += 1
        total_out[sender] += amount
        in_count[receiver] += 1
        total_in[receiver] += amount

        participants = (sender,) if sender == receiver else (sender, receiver)
        for acc in participants:
            # Перевод участвует в сборе, но сам по себе не характеризует плательщика.
            applicable = tx_findings
            account_score = score
            breakdown = (row.main_rule, row.main_rule_score, row.helper_score)
            if acc == sender:
                applicable = [
                    f for f in tx_findings
                    if f.rule_id != RULE_COLLECT_WITHDRAW or acc in f.primary_accounts
                ]
                if len(applicable) != len(tx_findings):
                    result = _score_transaction_findings(applicable, config)
                    account_score = result[0]
                    breakdown = result[2:5]

            tx_count[acc] += 1
            if acc not in best_breakdown or account_score > max_score[acc]:
                best_breakdown[acc] = (tx_id, *breakdown)
                max_score[acc] = account_score
            if account_score >= config.high_risk_threshold:
                flagged_tx_count[acc] += 1
            seen_keys = acc_finding_keys[acc]
            for f in applicable:
                if f.rule_id == RULE_AMOUNT_ANOMALY and breakdown[0] in amount_based_names:
                    continue
                key = (f.rule_id, f.transaction_ids)
                if key not in seen_keys:
                    seen_keys.add(key)
                    acc_findings[acc].append(f)

    all_accounts = sorted(tx_count.keys())
    rows: list[dict[str, object]] = []
    for acc in all_accounts:
        score = max_score[acc]
        best_tx, best_rule, main_points, helper_points = best_breakdown[acc]
        level = classify_risk_level(score, config)
        findings_list = acc_findings.get(acc, [])
        ordered = sorted(
            findings_list,
            key=lambda f: (
                not f.is_main,
                acc not in f.primary_accounts,
                -f.score,
                f.rule_id,
                f.reason,
            ),
        )
        main_ordered = [f for f in ordered if f.is_main]
        main_rule = main_ordered[0].rule_name if main_ordered else ""
        primary_main_hits = sum(
            1 for f in main_ordered if acc in f.primary_accounts
        )
        triggered_rules = list(dict.fromkeys(f.rule_name for f in ordered))
        reasons = _pick_reasons(ordered, config.max_reasons)

        rows.append(
            {
                "account_id": acc,
                "risk_score": score,
                "score_transaction_id": best_tx,
                "score_rule": best_rule,
                "main_rule_score": main_points,
                "helper_score": helper_points,
                "risk_level": level,
                "tx_count": tx_count[acc],
                "in_count": in_count[acc],
                "out_count": out_count[acc],
                "total_in": round(total_in[acc], 2),
                "total_out": round(total_out[acc], 2),
                "flagged_tx_count": flagged_tx_count[acc],
                "primary_main_hits": primary_main_hits,
                "main_rule": main_rule,
                "triggered_rules": triggered_rules,
                "reasons": reasons,
                "reasons_text": "; ".join(reasons),
            }
        )

    accounts_df = pd.DataFrame(rows)
    if not accounts_df.empty:
        accounts_df = accounts_df.sort_values(
            by=[
                "risk_score",
                "primary_main_hits",
                "flagged_tx_count",
                "total_out",
                "account_id",
            ],
            ascending=[False, False, False, False, True],
            kind="mergesort",
        ).reset_index(drop=True)
    return accounts_df


def score_transactions(
    df: pd.DataFrame,
    findings: list[RuleFinding] | None = None,
    config: RulesConfig = DEFAULT_CONFIG,
) -> AnalysisResult:
    """Рассчитывает риск-скоры и причины для транзакций и счетов."""
    if df.empty:
        empty_tx = df.copy()
        for col in (
            "risk_score",
            "risk_level",
            "main_rule",
            "main_rule_score",
            "helper_score",
            "triggered_rules",
            "reasons",
            "reasons_text",
        ):
            empty_tx[col] = pd.Series(dtype=object)
        empty_accounts = pd.DataFrame(
            columns=[
                "account_id",
                "score_transaction_id",
                "score_rule",
                "main_rule_score",
                "helper_score",
                "risk_score",
                "risk_level",
                "tx_count",
                "in_count",
                "out_count",
                "total_in",
                "total_out",
                "flagged_tx_count",
                "primary_main_hits",
                "main_rule",
                "triggered_rules",
                "reasons",
                "reasons_text",
            ]
        )
        return AnalysisResult(transactions=empty_tx, accounts=empty_accounts, findings=[])

    if findings is None:
        findings = run_all_rules(df, config)

    findings_by_tx: dict[str, list[RuleFinding]] = defaultdict(list)
    for finding in findings:
        for tx_id in finding.transaction_ids:
            findings_by_tx[tx_id].append(finding)

    scores: list[int] = []
    levels: list[str] = []
    main_rules: list[str] = []
    main_scores: list[int] = []
    helper_scores: list[int] = []
    triggered_list: list[list[str]] = []
    reasons_list: list[list[str]] = []
    reasons_texts: list[str] = []

    for tx_id in df["transaction_id"].astype(str).tolist():
        (
            score,
            level,
            main_rule,
            main_score,
            helper_score,
            triggered_rules,
            reasons,
        ) = _score_transaction_findings(findings_by_tx.get(tx_id, []), config)
        scores.append(score)
        levels.append(level)
        main_rules.append(main_rule)
        main_scores.append(main_score)
        helper_scores.append(helper_score)
        triggered_list.append(triggered_rules)
        reasons_list.append(reasons)
        reasons_texts.append("; ".join(reasons))

    scored_tx = df.copy()
    scored_tx["risk_score"] = scores
    scored_tx["risk_level"] = levels
    scored_tx["main_rule"] = main_rules
    scored_tx["main_rule_score"] = main_scores
    scored_tx["helper_score"] = helper_scores
    scored_tx["triggered_rules"] = triggered_list
    scored_tx["reasons"] = reasons_list
    scored_tx["reasons_text"] = reasons_texts

    scored_tx = scored_tx.sort_values(
        by=["risk_score", "timestamp", "transaction_id"],
        ascending=[False, True, True],
        kind="mergesort",
    ).reset_index(drop=True)

    accounts_df = _build_account_scores(scored_tx, findings_by_tx, config)
    return AnalysisResult(
        transactions=scored_tx,
        accounts=accounts_df,
        findings=list(findings),
    )


def analyze_transactions(
    df: pd.DataFrame,
    config: RulesConfig = DEFAULT_CONFIG,
) -> AnalysisResult:
    """Единая точка входа: запускает правила и считает скоры."""
    findings = run_all_rules(df, config)
    return score_transactions(df, findings=findings, config=config)
