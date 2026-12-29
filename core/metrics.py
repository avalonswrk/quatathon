"""Показатели выбранного счёта для ручного разбора, независимые от скоринга."""

from __future__ import annotations

from dataclasses import dataclass
from math import log1p, log2

import networkx as nx
import pandas as pd


@dataclass(frozen=True)
class AccountMetrics:
    ptr: float
    pause_minutes: float | None
    rush_index: float
    pause_cv: float | None
    betweenness: float
    d_in: int


def _betweenness(transactions: pd.DataFrame, account: str) -> float:
    """Доля кратчайших направленных путей через выбранный счёт."""
    graph = nx.DiGraph()
    graph.add_edges_from(sorted(set(zip(transactions.sender_account, transactions.receiver_account))))
    # Через счёт могут проходить только пути от его предков к потомкам.
    # В обратном графе ответ тот же, поэтому начинаем с меньшей стороны.
    sources = nx.ancestors(graph, account)
    targets = nx.descendants(graph, account)
    if len(sources) > len(targets):
        graph = graph.reverse(copy=False)
        sources, targets = targets, sources
    return nx.betweenness_centrality_subset(
        graph, sorted(sources), targets, normalized=True
    )[account]


def account_metrics(transactions: pd.DataFrame, account: str) -> AccountMetrics:
    """Считать показатели по всему файлу, исключая переводы самому себе."""
    transfers = transactions.loc[transactions.sender_account != transactions.receiver_account]
    incoming = transfers.loc[transfers.receiver_account == account].sort_values("timestamp")
    outgoing = transfers.loc[transfers.sender_account == account].sort_values("timestamp")
    d_in = incoming.sender_account.nunique()
    gaps = outgoing.timestamp.diff().dt.total_seconds().dropna()
    cv = None
    if len(gaps) >= 3 and gaps.mean() > 0:
        cv = float(gaps.std(ddof=0) / gaps.mean())

    if incoming.empty or outgoing.empty:
        return AccountMetrics(0., None, 0., cv, 0., d_in)

    # Каждая исходящая операция может быть связана только с одним приходом.
    matched = pd.merge_asof(
        outgoing[["timestamp", "amount"]],
        incoming[["timestamp"]].rename(columns={"timestamp": "received_at"}),
        left_on="timestamp", right_on="received_at", direction="backward",
        allow_exact_matches=False, tolerance=pd.Timedelta(minutes=60),
    ).dropna(subset=["received_at"])
    total = float(incoming.amount.sum())
    ptr = min(float(matched.amount.sum()) / total, 1.) if total > 0 else 0.
    pause = None
    rush = 0.
    if not matched.empty:
        delays = matched.timestamp - matched.received_at
        pause = float(delays.dt.total_seconds().median() / 60)
        rush = ptr * log2(1 + d_in) / log1p(max(pause, 1))
    return AccountMetrics(ptr, pause, rush, cv, _betweenness(transfers, account), d_in)
