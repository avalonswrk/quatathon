"""Правила выявления подозрительных переводов и цепочек посредников.

Каждое правило возвращает список структурированных находок ``RuleFinding``.
В коде нет жёстко заданных номеров счетов — все проверки опираются только
на поведение, суммы, временные окна и пороги из ``core.config``.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field, replace
from math import asin, cos, radians, sin, sqrt
from typing import Any

import pandas as pd

from core.config import (
    ALERT_RULES, NEAR_RULES, NEAR_TRANSIT, NEAR_COLLECT, NEAR_SPLIT, NEAR_NEW_ACCOUNT,
    CITY_COORDS,
    DEFAULT_CONFIG,
    RULE_IMPOSSIBLE_TRAVEL,
    RULE_AMOUNT_SPIKE,
    RULE_STRUCTURING,
    RULE_NIGHT_BURST,
    RULE_SPLIT_TRANSIT,
    RULE_NEW_ACCOUNT_VELOCITY,

    RULE_AMOUNT_ANOMALY,
    RULE_COLLECT_WITHDRAW,
    RULE_CYCLE,
    RULE_LABELS,
    RULE_NIGHT_TIME,
    RULE_SPLIT_COLLECT,
    RULE_TRANSIT,
    RULE_YOUNG_ACCOUNT,
    RulesConfig,
)

MINUTE_NS = 60 * 1_000_000_000
HOUR_NS = 3600 * 1_000_000_000


@dataclass(frozen=True)
class TxRecord:
    """Компактное представление одной транзакции для быстрого анализа правил."""

    tx_id: str
    ts: pd.Timestamp
    ts_ns: int
    sender: str
    receiver: str
    amount: float
    age_days: int
    channel: str
    city: str


@dataclass(frozen=True)
class RuleFinding:
    """Срабатывание одного правила с точными счетами, операциями и причиной."""

    rule_id: str
    rule_name: str
    score: int
    is_main: bool
    transaction_ids: tuple[str, ...]
    primary_accounts: tuple[str, ...]
    involved_accounts: tuple[str, ...]
    reason: str
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def is_near(self) -> bool:
        return self.rule_id in NEAR_RULES


def format_amount(value: float) -> str:
    """Форматирует сумму с пробелами между разрядами."""
    if abs(value - round(value)) < 1e-6:
        return f"{int(round(value)):,}".replace(",", " ")
    return f"{value:,.2f}".replace(",", " ")


def format_dt(ts: pd.Timestamp) -> str:
    """Форматирует дату и время в понятном для аналитика виде."""
    return ts.strftime("%d.%m.%Y %H:%M")


def format_duration_minutes(total_minutes: float) -> str:
    """Форматирует длительность в минутах/часах на русском языке."""
    minutes = max(0, int(round(total_minutes)))
    if minutes < 60:
        return f"{minutes} мин"
    hours, rem = divmod(minutes, 60)
    if rem == 0:
        return f"{hours} ч"
    return f"{hours} ч {rem} мин"


def _build_records(df: pd.DataFrame) -> list[TxRecord]:
    records: list[TxRecord] = []
    for row in df.itertuples(index=False):
        ts = pd.Timestamp(row.timestamp)
        records.append(
            TxRecord(
                tx_id=str(row.transaction_id),
                ts=ts,
                ts_ns=int(ts.as_unit("ns").value),
                sender=str(row.sender_account),
                receiver=str(row.receiver_account),
                amount=float(row.amount),
                age_days=int(row.sender_account_age_days),
                channel=str(row.channel),
                city=str(row.city),
            )
        )
    records.sort(key=lambda r: (r.ts_ns, r.tx_id))
    return records


def _index_by_account(
    records: list[TxRecord],
    exclude_self_transfers: bool = True,
) -> tuple[
    dict[str, list[TxRecord]],
    dict[str, list[int]],
    dict[str, list[TxRecord]],
    dict[str, list[int]],
]:
    incoming: dict[str, list[TxRecord]] = defaultdict(list)
    outgoing: dict[str, list[TxRecord]] = defaultdict(list)
    for rec in records:
        if exclude_self_transfers and rec.sender == rec.receiver:
            continue
        incoming[rec.receiver].append(rec)
        outgoing[rec.sender].append(rec)

    incoming_ts = {acc: [r.ts_ns for r in txs] for acc, txs in incoming.items()}
    outgoing_ts = {acc: [r.ts_ns for r in txs] for acc, txs in outgoing.items()}
    return incoming, incoming_ts, outgoing, outgoing_ts


def _dedupe_accounts(accounts: list[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(accounts))


def _leave_one_out_median(sorted_values: list[float], remove_idx: int) -> float:
    """Вычисляет медиану списка без элемента по индексу ``remove_idx`` за O(1)."""
    remaining = len(sorted_values) - 1
    mid = remaining // 2

    def value_at(pos: int) -> float:
        return sorted_values[pos] if pos < remove_idx else sorted_values[pos + 1]

    if remaining % 2 == 1:
        return value_at(mid)
    return (value_at(mid - 1) + value_at(mid)) / 2.0


def detect_transit(
    records: list[TxRecord],
    config: RulesConfig = DEFAULT_CONFIG,
) -> list[RuleFinding]:
    """Транзит: получено >= 100 000 и за 60 минут отправлено 85–100% дальше.

    Используется сопоставление 1-к-1 (FIFO), чтобы массовые выплаты вроде
    зарплаты (1 крупный приход → много мелких исходящих) не давали ложных
    срабатываний. Возврат тому же отправителю исключается (это круг, а не транзит).
    Пары соединяются, если выход одной и вход следующей — одна и та же операция.
    """
    incoming, _, outgoing, outgoing_ts = _index_by_account(records)
    window_ns = config.transit_window_minutes * MINUTE_NS
    eps = config.transit_ratio_epsilon
    next_tx: dict[str, TxRecord] = {}
    used_out_ids: set[str] = set()

    for account in sorted(incoming.keys()):
        in_txs = incoming[account]
        out_txs = outgoing.get(account)
        if not out_txs:
            continue
        out_times = outgoing_ts[account]

        for in_tx in in_txs:
            if in_tx.amount < config.transit_min_incoming_amount:
                continue

            left = bisect_left(out_times, in_tx.ts_ns)
            right = bisect_right(out_times, in_tx.ts_ns + window_ns)
            matched_out: TxRecord | None = None

            for idx in range(left, right):
                candidate = out_txs[idx]
                if candidate.tx_id in used_out_ids or candidate.tx_id == in_tx.tx_id:
                    continue
                if candidate.receiver == in_tx.sender:
                    continue
                ratio = candidate.amount / in_tx.amount
                if (config.transit_min_ratio - eps) <= ratio <= (config.transit_max_ratio + eps):
                    matched_out = candidate
                    break

            if matched_out is None:
                continue

            used_out_ids.add(matched_out.tx_id)
            next_tx[in_tx.tx_id] = matched_out

    # У операции не более одного предшественника и одного продолжения (FIFO).
    # Сначала идём от начала каждой цепочки. При равных метках времени могут
    # остаться замкнутые цепочки без начала, их забираем вторым проходом.
    starts = [tx for tx in records if tx.tx_id in next_tx and tx.tx_id not in used_out_ids]
    findings: list[RuleFinding] = []
    for first in starts + records:
        if first.tx_id not in next_tx:
            continue
        path = [first]
        intermediaries = []
        while path[-1].tx_id in next_tx:
            following = next_tx.pop(path[-1].tx_id)
            intermediaries.append(following.sender)
            if following.tx_id == first.tx_id:
                break
            path.append(following)
        findings.append(_transit_finding(path, intermediaries, config))
    return findings


def _transit_finding(
    path: list[TxRecord], intermediaries: list[str], config: RulesConfig
) -> RuleFinding:
    first, last = path[0], path[-1]
    route = [first.sender] + [tx.receiver for tx in path]
    delta_min = (last.ts_ns - first.ts_ns) / MINUTE_NS
    metadata = {
        "chain_accounts": route,
        "hops": len(path),
        "duration_minutes": delta_min,
    }
    if len(path) == 2:
        ratio = last.amount / first.amount
        reason = (
            f"Транзит через счёт {first.receiver}: {format_dt(first.ts)} получено "
            f"{format_amount(first.amount)} от {first.sender}, через "
            f"{format_duration_minutes(delta_min)} ({last.ts.strftime('%H:%M')}) "
            f"отправлено {format_amount(last.amount)} ({ratio * 100:.1f}%) "
            f"на {last.receiver}."
        )
        metadata.update(
            transit_account=first.receiver,
            in_tx_id=first.tx_id,
            out_tx_id=last.tx_id,
            ratio=ratio,
            delta_minutes=delta_min,
        )
    else:
        amounts = " → ".join(format_amount(tx.amount) for tx in path)
        reason = (
            f"Транзит по цепочке {' → '.join(route)} "
            f"с {format_dt(first.ts)} до {format_dt(last.ts)}. "
            f"Суммы переводов по порядку — {amounts}."
        )
    return RuleFinding(
        rule_id=RULE_TRANSIT,
        rule_name=RULE_LABELS[RULE_TRANSIT],
        score=config.transit_score,
        is_main=True,
        transaction_ids=tuple(tx.tx_id for tx in path),
        primary_accounts=_dedupe_accounts(intermediaries),
        involved_accounts=_dedupe_accounts(route),
        reason=reason,
        metadata=metadata,
    )


def _compute_latest_return_times(
    start_node: str,
    window_start_ns: int,
    window_end_ns: int,
    max_remaining_hops: int,
    incoming: dict[str, list[TxRecord]],
    incoming_ts: dict[str, list[int]],
) -> list[dict[str, int]]:
    """Для каждого числа шагов r=1..max_remaining_hops находит максимальное время,
    из которого ещё можно вернуться в ``start_node`` не позднее ``window_end_ns``.
    """
    latest_by_hops: list[dict[str, int]] = [{} for _ in range(max_remaining_hops + 1)]
    if start_node not in incoming:
        return latest_by_hops

    # r = 1: прямые входящие рёбра в start_node внутри окна
    step1: dict[str, int] = {}
    in_txs = incoming[start_node]
    in_times = incoming_ts[start_node]
    left = bisect_left(in_times, window_start_ns)
    right = bisect_right(in_times, window_end_ns)
    for idx in range(left, right):
        edge = in_txs[idx]
        prev = step1.get(edge.sender)
        if prev is None or edge.ts_ns > prev:
            step1[edge.sender] = edge.ts_ns
    latest_by_hops[1] = step1

    if not step1:
        return latest_by_hops

    for hops in range(2, max_remaining_hops + 1):
        prev_map = latest_by_hops[hops - 1]
        cur_map = dict(prev_map)
        for node, max_ts in prev_map.items():
            node_in = incoming.get(node)
            if not node_in:
                continue
            node_times = incoming_ts[node]
            lo = bisect_left(node_times, window_start_ns)
            hi = bisect_right(node_times, max_ts)
            for idx in range(lo, hi):
                edge = node_in[idx]
                existing = cur_map.get(edge.sender)
                if existing is None or edge.ts_ns > existing:
                    cur_map[edge.sender] = edge.ts_ns
        latest_by_hops[hops] = cur_map

    return latest_by_hops


def detect_cycles(
    records: list[TxRecord],
    config: RulesConfig = DEFAULT_CONFIG,
) -> list[RuleFinding]:
    """Круг: возврат на исходный счёт за 2–5 переводов в пределах 48 часов,
    строго по порядку времени (неубывающие метки), каждый перевод >= 50 000.
    """
    eligible = [
        r for r in records if r.amount >= config.cycle_min_amount and r.sender != r.receiver
    ]
    incoming, incoming_ts, outgoing, outgoing_ts = _index_by_account(eligible)
    window_ns = int(round(config.cycle_window_hours * HOUR_NS))
    max_remaining = config.cycle_max_hops - 1

    seen_cycles: set[frozenset[str]] = set()
    findings: list[RuleFinding] = []

    for start_edge in eligible:
        start_node = start_edge.sender
        first_hop = start_edge.receiver
        if start_node not in incoming or first_hop not in outgoing:
            continue

        window_end_ns = start_edge.ts_ns + window_ns
        latest_by_hops = _compute_latest_return_times(
            start_node=start_node,
            window_start_ns=start_edge.ts_ns,
            window_end_ns=window_end_ns,
            max_remaining_hops=max_remaining,
            incoming=incoming,
            incoming_ts=incoming_ts,
        )
        first_limit = latest_by_hops[max_remaining].get(first_hop)
        if first_limit is None or start_edge.ts_ns > first_limit:
            continue

        found_for_start = 0
        path: list[TxRecord] = [start_edge]
        visited: set[str] = {start_node, first_hop}

        def dfs(curr_node: str, curr_ts_ns: int, depth: int) -> None:
            nonlocal found_for_start
            if found_for_start >= config.cycle_max_results_per_start_edge:
                return

            rem_hops = config.cycle_max_hops - depth
            limit_ts = latest_by_hops[rem_hops].get(curr_node)
            if limit_ts is None or curr_ts_ns > limit_ts:
                return

            out_txs = outgoing.get(curr_node)
            if not out_txs:
                return
            out_times = outgoing_ts[curr_node]
            lo = bisect_left(out_times, curr_ts_ns)
            hi = bisect_right(out_times, limit_ts)

            for idx in range(lo, hi):
                if found_for_start >= config.cycle_max_results_per_start_edge:
                    return
                edge = out_txs[idx]
                next_node = edge.receiver
                next_depth = depth + 1

                if next_node == start_node:
                    if next_depth >= config.cycle_min_hops:
                        cycle_path = path + [edge]
                        cycle_key = frozenset(item.tx_id for item in cycle_path)
                        if cycle_key in seen_cycles:
                            continue
                        seen_cycles.add(cycle_key)
                        found_for_start += 1

                        chain_nodes = [cycle_path[0].sender] + [
                            item.receiver for item in cycle_path
                        ]
                        min_amt = min(item.amount for item in cycle_path)
                        max_amt = max(item.amount for item in cycle_path)
                        dur_min = (cycle_path[-1].ts_ns - cycle_path[0].ts_ns) / MINUTE_NS
                        amount_desc = (
                            f"сумма {format_amount(min_amt)}"
                            if abs(max_amt - min_amt) < 1e-6
                            else f"суммы от {format_amount(min_amt)} до {format_amount(max_amt)}"
                        )
                        reason = (
                            f"Круг. Деньги вернулись на исходный счёт за "
                            f"{format_duration_minutes(dur_min)}: "
                            f"{' → '.join(chain_nodes)} "
                            f"({format_dt(cycle_path[0].ts)}–{format_dt(cycle_path[-1].ts)}), "
                            f"{amount_desc}."
                        )
                        findings.append(
                            RuleFinding(
                                rule_id=RULE_CYCLE,
                                rule_name=RULE_LABELS[RULE_CYCLE],
                                score=config.cycle_score,
                                is_main=True,
                                transaction_ids=tuple(item.tx_id for item in cycle_path),
                                primary_accounts=_dedupe_accounts(chain_nodes[:-1]),
                                involved_accounts=_dedupe_accounts(chain_nodes[:-1]),
                                reason=reason,
                                metadata={
                                    "chain_accounts": chain_nodes,
                                    "hops": next_depth,
                                    "duration_minutes": dur_min,
                                },
                            )
                        )
                elif next_depth < config.cycle_max_hops and next_node not in visited:
                    next_rem = config.cycle_max_hops - next_depth
                    next_limit = latest_by_hops[next_rem].get(next_node)
                    if next_limit is not None and edge.ts_ns <= next_limit:
                        visited.add(next_node)
                        path.append(edge)
                        dfs(next_node, edge.ts_ns, next_depth)
                        path.pop()
                        visited.remove(next_node)

        dfs(first_hop, start_edge.ts_ns, 1)

    return findings


def detect_split_collect(
    records: list[TxRecord],
    config: RulesConfig = DEFAULT_CONFIG,
) -> list[RuleFinding]:
    """Дробление и сборка: отправитель перевёл деньги минимум на 3 посредников,
    и они за 2 часа переслали их одному конечному получателю.

    Проверка коэффициента пересылки (по умолчанию 70–105%) защищает от ложных
    срабатываний (например, когда сотрудники с одной зарплатой независимо покупают
    товар в одном магазине).
    """
    _, _, outgoing, outgoing_ts = _index_by_account(records)
    window_ns = int(round(config.split_collect_window_hours * HOUR_NS))
    eps = 1e-9

    pairs_by_sr: dict[tuple[str, str], list[tuple[TxRecord, TxRecord]]] = defaultdict(list)

    for in_tx in records:
        if in_tx.sender == in_tx.receiver:
            continue
        if in_tx.amount <= config.split_collect_min_leg_amount:
            continue
        intermediary = in_tx.receiver
        out_txs = outgoing.get(intermediary)
        if not out_txs:
            continue
        out_times = outgoing_ts[intermediary]
        lo = bisect_left(out_times, in_tx.ts_ns)
        hi = bisect_right(out_times, in_tx.ts_ns + window_ns)

        for idx in range(lo, hi):
            out_tx = out_txs[idx]
            receiver = out_tx.receiver
            if receiver == in_tx.sender or receiver == intermediary:
                continue
            if out_tx.amount <= config.split_collect_min_leg_amount:
                continue
            ratio = out_tx.amount / in_tx.amount
            if (
                config.split_collect_min_forward_ratio - eps
                <= ratio
                <= config.split_collect_max_forward_ratio + eps
            ):
                pairs_by_sr[(in_tx.sender, receiver)].append((in_tx, out_tx))

    findings: list[RuleFinding] = []

    for (sender, final_receiver) in sorted(pairs_by_sr.keys()):
        pairs = pairs_by_sr[(sender, final_receiver)]
        all_intermediaries = {in_tx.receiver for in_tx, _ in pairs}
        if len(all_intermediaries) < config.split_collect_min_intermediaries:
            continue

        window_starts = sorted({in_tx.ts_ns for in_tx, _ in pairs})
        candidates: list[
            tuple[int, float, int, int, list[tuple[TxRecord, TxRecord]]]
        ] = []

        for w_start in window_starts:
            w_end = w_start + window_ns
            # Выбираем по одной наиболее согласованной паре на посредника в окне.
            best_by_mid: dict[str, tuple[TxRecord, TxRecord]] = {}
            for in_tx, out_tx in pairs:
                if in_tx.ts_ns < w_start or out_tx.ts_ns > w_end:
                    continue
                mid = in_tx.receiver
                cur = best_by_mid.get(mid)
                if cur is None:
                    best_by_mid[mid] = (in_tx, out_tx)
                else:
                    new_diff = abs((out_tx.amount / in_tx.amount) - 1.0)
                    cur_diff = abs((cur[1].amount / cur[0].amount) - 1.0)
                    if (new_diff, in_tx.ts_ns, out_tx.ts_ns) < (
                        cur_diff,
                        cur[0].ts_ns,
                        cur[1].ts_ns,
                    ):
                        best_by_mid[mid] = (in_tx, out_tx)

            if len(best_by_mid) < config.split_collect_min_intermediaries:
                continue

            chosen = sorted(
                best_by_mid.values(),
                key=lambda pair: (pair[0].ts_ns, pair[0].receiver, pair[1].ts_ns),
            )
            total_in = sum(pair[0].amount for pair in chosen)
            span_ns = max(pair[1].ts_ns for pair in chosen) - min(
                pair[0].ts_ns for pair in chosen
            )
            candidates.append((len(chosen), total_in, -span_ns, -w_start, chosen))

        if not candidates:
            continue

        candidates.sort(reverse=True)
        used_tx_ids: set[str] = set()

        for _, total_in, _, _, chosen in candidates:
            candidate_tx_ids = {
                tx_id for in_tx, out_tx in chosen for tx_id in (in_tx.tx_id, out_tx.tx_id)
            }
            if candidate_tx_ids & used_tx_ids:
                continue
            used_tx_ids.update(candidate_tx_ids)

            intermediaries = [pair[0].receiver for pair in chosen]
            total_out = sum(pair[1].amount for pair in chosen)
            ratio_pct = (total_out / total_in) * 100.0 if total_in > 0 else 0.0
            first_ts = min(pair[0].ts for pair in chosen)
            last_ts = max(pair[1].ts for pair in chosen)
            ordered_tx_ids = tuple(
                tx_id for in_tx, out_tx in chosen for tx_id in (in_tx.tx_id, out_tx.tx_id)
            )
            mids_text = ", ".join(intermediaries[:5])
            if len(intermediaries) > 5:
                mids_text += f" и ещё {len(intermediaries) - 5}"

            reason = (
                f"Дробление и сборка: счёт {sender} "
                f"{format_dt(first_ts)}–{format_dt(last_ts)} перевёл "
                f"{format_amount(total_in)} через группу из {len(intermediaries)} посредников "
                f"({mids_text}) на счёт {final_receiver} "
                f"(дошло {format_amount(total_out)}, {ratio_pct:.1f}%)."
            )
            findings.append(
                RuleFinding(
                    rule_id=RULE_SPLIT_COLLECT,
                    rule_name=RULE_LABELS[RULE_SPLIT_COLLECT],
                    score=config.split_collect_score,
                    is_main=True,
                    transaction_ids=ordered_tx_ids,
                    primary_accounts=(sender, final_receiver),
                    involved_accounts=_dedupe_accounts(
                        [sender, *intermediaries, final_receiver]
                    ),
                    reason=reason,
                    metadata={
                        "sender": sender,
                        "receiver": final_receiver,
                        "intermediaries": intermediaries,
                        "total_in": total_in,
                        "total_out": total_out,
                    },
                )
            )

    return findings


def detect_collect_withdraw(
    records: list[TxRecord],
    config: RulesConfig = DEFAULT_CONFIG,
) -> list[RuleFinding]:
    """Сбор и вывод: минимум 8 разных отправителей (6–7 для почти схемы) за 48 часов,
    затем за 24 часа уходит от 80% полученного.

    Магазины с большим числом входящих переводов без массового вывода >= 80%
    за следующие 24 часа под правило не попадают.
    """
    incoming, incoming_ts, outgoing, outgoing_ts = _index_by_account(records)
    in_window_ns = int(round(config.collect_withdraw_in_window_hours * HOUR_NS))
    out_window_ns = int(round(config.collect_withdraw_out_window_hours * HOUR_NS))
    eps = 1e-9

    findings: list[RuleFinding] = []

    for account in sorted(incoming.keys()):
        in_txs = incoming[account]
        out_txs = outgoing.get(account)
        if not out_txs:
            continue
        if len({tx.sender for tx in in_txs}) < min(config.near_collect_min_senders, config.collect_withdraw_min_senders):
            continue

        in_times = incoming_ts[account]
        out_times = outgoing_ts[account]
        candidates: list[
            tuple[int, float, float, int, list[TxRecord], list[TxRecord]]
        ] = []

        for end_idx, end_tx in enumerate(in_txs):
            in_left = bisect_left(in_times, end_tx.ts_ns - in_window_ns)
            in_slice = in_txs[in_left : end_idx + 1]
            distinct_senders = {tx.sender for tx in in_slice}
            near = len(distinct_senders) < config.collect_withdraw_min_senders
            if near and len(distinct_senders) < config.near_collect_min_senders:
                continue

            out_left = (bisect_right if near else bisect_left)(out_times, end_tx.ts_ns)
            out_right = bisect_right(out_times, end_tx.ts_ns + out_window_ns)
            if out_left >= out_right:
                continue
            out_slice = out_txs[out_left:out_right]
            total_in = sum(tx.amount for tx in in_slice)
            total_out = sum(tx.amount for tx in out_slice)
            ratio = total_out / total_in if total_in > 0 else 0.0
            # Не выдавать частичный префикс сбора за отдельную почти-схему.
            if near and end_idx + 1 < len(in_txs) and in_times[end_idx + 1] <= out_slice[0].ts_ns:
                continue
            if ratio + eps >= config.collect_withdraw_min_out_ratio:
                candidates.append(
                    (len(distinct_senders), total_in, ratio, -end_idx, in_slice, out_slice)
                )

        if not candidates:
            continue

        candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)
        used_in_ids: set[str] = set()

        for sender_count, total_in, ratio, _, in_slice, out_slice in candidates:
            in_ids = [tx.tx_id for tx in in_slice]
            if any(tx_id in used_in_ids for tx_id in in_ids):
                continue
            used_in_ids.update(in_ids)

            out_ids = [tx.tx_id for tx in out_slice]
            total_out = sum(tx.amount for tx in out_slice)
            out_dur_min = (out_slice[-1].ts_ns - in_slice[-1].ts_ns) / MINUTE_NS
            ratio_pct = ratio * 100.0
            unique_senders = list(dict.fromkeys(tx.sender for tx in in_slice))
            unique_receivers = list(dict.fromkeys(tx.receiver for tx in out_slice))

            reason = (
                f"Сбор и вывод на счёте {account}: "
                f"{format_dt(in_slice[0].ts)}–{format_dt(in_slice[-1].ts)} получено "
                f"{format_amount(total_in)} от {sender_count} отправителей, затем за "
                f"{format_duration_minutes(out_dur_min)} выведено "
                f"{format_amount(total_out)} ({ratio_pct:.1f}%)."
            )
            near = sender_count < config.collect_withdraw_min_senders
            rule = NEAR_COLLECT if near else RULE_COLLECT_WITHDRAW
            if near:
                reason = (f"{RULE_LABELS[rule]}: {sender_count} отправителей "
                          f"(порог {config.collect_withdraw_min_senders}), выведено {ratio_pct:.1f}% "
                          f"из {format_amount(total_in)} ₸ на счёте {account}.")
            findings.append(
                RuleFinding(
                    rule_id=rule,
                    rule_name=RULE_LABELS[rule],
                    score=config.near_base if near else config.collect_withdraw_score,
                    is_main=not near,
                    transaction_ids=tuple(dict.fromkeys(in_ids + out_ids)),
                    primary_accounts=(account,),
                    involved_accounts=_dedupe_accounts(
                        [account, *unique_senders, *unique_receivers]
                    ),
                    reason=reason,
                    metadata={
                        "collector_account": account,
                        "sender_count": sender_count,
                        "total_in": total_in,
                        "total_out": total_out,
                        "ratio": ratio,
                        "in_tx_ids": in_ids,
                        "out_tx_ids": out_ids,
                    },
                )
            )

    return findings


def detect_young_accounts(
    records: list[TxRecord],
    config: RulesConfig = DEFAULT_CONFIG,
) -> list[RuleFinding]:
    """Вспомогательное правило: счёт отправителя моложе 30 дней (+10)."""
    findings: list[RuleFinding] = []
    for rec in records:
        if rec.age_days < config.young_account_max_days:
            reason = (
                f"Возраст счёта отправителя {rec.sender} — {rec.age_days} дн. "
                f"(моложе {config.young_account_max_days} дн.)."
            )
            findings.append(
                RuleFinding(
                    rule_id=RULE_YOUNG_ACCOUNT,
                    rule_name=RULE_LABELS[RULE_YOUNG_ACCOUNT],
                    score=config.young_account_score,
                    is_main=False,
                    transaction_ids=(rec.tx_id,),
                    primary_accounts=(rec.sender,),
                    involved_accounts=(rec.sender,),
                    reason=reason,
                    metadata={"age_days": rec.age_days},
                )
            )
    return findings


def detect_night_transactions(
    records: list[TxRecord],
    config: RulesConfig = DEFAULT_CONFIG,
) -> list[RuleFinding]:
    """Вспомогательное правило: перевод в ночное время 00:00–05:00 (+10)."""
    findings: list[RuleFinding] = []
    for rec in records:
        if config.night_start_hour <= rec.ts.hour < config.night_end_hour:
            reason = (
                f"Ночной перевод на сумму {format_amount(rec.amount)} в "
                f"{rec.ts.strftime('%H:%M')} (интервал "
                f"{config.night_start_hour:02d}:00–{config.night_end_hour:02d}:00)."
            )
            findings.append(
                RuleFinding(
                    rule_id=RULE_NIGHT_TIME,
                    rule_name=RULE_LABELS[RULE_NIGHT_TIME],
                    score=config.night_score,
                    is_main=False,
                    transaction_ids=(rec.tx_id,),
                    primary_accounts=(rec.sender,),
                    involved_accounts=_dedupe_accounts([rec.sender, rec.receiver]),
                    reason=reason,
                    metadata={"hour": rec.ts.hour},
                )
            )
    return findings


def _distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Расстояние по дуге большого круга между центрами городов."""
    lat1, lon1 = map(radians, a)
    lat2, lon2 = map(radians, b)
    h = sin((lat2 - lat1) / 2)**2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2)**2
    return 2 * 6371.0 * asin(sqrt(min(1.0, h)))


def _travel(previous: TxRecord, tx: TxRecord, median: float, config: RulesConfig):
    first = CITY_COORDS.get(previous.city.strip().casefold())
    second = CITY_COORDS.get(tx.city.strip().casefold())
    hours = (tx.ts_ns - previous.ts_ns) / HOUR_NS
    if first is None or second is None or first == second or hours <= 0:
        return None
    speed = _distance_km(first, second) / hours
    if speed <= config.travel_speed_kmh:
        return None
    reason = (
        f"Невозможное перемещение · {tx.sender}: {previous.city} "
        f"({previous.tx_id}, {format_dt(previous.ts)}) → {tx.city} ({format_dt(tx.ts)}). "
        f"Расчётная скорость {format_amount(round(speed))} км/ч. Перевод на {tx.receiver} — "
        f"{format_amount(tx.amount)} ₸, медиана остальных — {format_amount(median)} ₸."
    )
    return RuleFinding(
        RULE_IMPOSSIBLE_TRAVEL, RULE_LABELS[RULE_IMPOSSIBLE_TRAVEL], config.travel_score,
        True, (tx.tx_id,), (tx.sender,), (tx.sender, tx.receiver), reason,
        {"previous_id": previous.tx_id, "speed_kmh": speed, "median_other": median},
    )


def _amount_findings(records: list[TxRecord], config: RulesConfig):
    """Одна сортировка сумм на отправителя для всех трёх сравнений с медианой."""
    by_sender = defaultdict(list)
    payers = defaultdict(set)
    for tx in records:  # _build_records уже отсортировал по времени и ID
        by_sender[tx.sender].append(tx)
        payers[tx.receiver].add(tx.sender)

    for sender, rows in by_sender.items():
        history = len(rows) - 1
        if history < min(config.amount_history_min_count, config.anomaly_min_history):
            continue
        amounts = sorted(tx.amount for tx in rows)
        for i, tx in enumerate(rows):
            # При одинаковых суммах удаление любого вхождения даёт ту же медиану.
            median = _leave_one_out_median(amounts, bisect_left(amounts, tx.amount))
            if median <= 0:
                continue
            ratio = tx.amount / median
            if history >= config.anomaly_min_history and tx.amount >= max(
                config.anomaly_min_amount, config.anomaly_amount_multiplier * median
            ):
                yield RuleFinding(
                    RULE_AMOUNT_ANOMALY, RULE_LABELS[RULE_AMOUNT_ANOMALY], config.anomaly_score,
                    False, (tx.tx_id,), (sender,), _dedupe_accounts([sender, tx.receiver]),
                    f"Сумма {format_amount(tx.amount)} в {ratio:.1f}× выше обычной "
                    f"для счёта {sender} (медиана остальных переводов {format_amount(median)}).",
                    {"median_other": median, "ratio": ratio},
                )
            if history < config.amount_history_min_count or sender == tx.receiver:
                continue
            if i and tx.amount >= config.travel_min_multiplier * median:
                finding = _travel(rows[i - 1], tx, median, config)
                if finding:
                    yield finding
            count = len(payers[tx.receiver])
            if (tx.amount >= config.spike_min_amount and tx.amount >= config.spike_min_multiplier * median
                    and count < config.spike_payer_limit):
                yield RuleFinding(
                    RULE_AMOUNT_SPIKE, RULE_LABELS[RULE_AMOUNT_SPIKE], config.spike_score,
                    True, (tx.tx_id,), (sender,), (sender, tx.receiver),
                    f"Резкий выброс суммы · {format_dt(tx.ts)} · {sender} → {tx.receiver}: "
                    f"{format_amount(tx.amount)} ₸, в {ratio:.1f} раза больше медианы "
                    f"остальных переводов ({format_amount(median)} ₸). "
                    f"Разных плательщиков у получателя — {count}.",
                    {"median_other": median, "ratio": ratio, "payer_count": count},
                )


def detect_amount_anomalies(
    records: list[TxRecord], config: RulesConfig = DEFAULT_CONFIG,
) -> list[RuleFinding]:
    """Только вспомогательный признак аномальной суммы."""
    return [f for f in _amount_findings(records, config) if f.rule_id == RULE_AMOUNT_ANOMALY]


def _group(rule, score, rows, account, detail):
    involved = _dedupe_accounts([a for tx in rows for a in (tx.sender, tx.receiver)])
    interval = f"{format_dt(rows[0].ts)} — {format_dt(rows[-1].ts)}"
    return RuleFinding(
        rule, RULE_LABELS[rule], score, rule in ALERT_RULES, tuple(t.tx_id for t in rows),
        (account,), involved, f"{RULE_LABELS[rule]} · {account} · {interval}. {detail}",
    )


def _windows(rows, duration, count, minimum=0):
    """Максимальные окна, включая обе границы и частичные пересечения."""
    end = previous = 0
    total = 0.
    for start, first in enumerate(rows):
        while end < len(rows) and rows[end].ts_ns <= first.ts_ns + duration:
            total += rows[end].amount
            end += 1
        if end > previous and end - start >= count and total >= minimum:
            yield rows[start:end], total
            previous = end
        total -= first.amount


def detect_series(records: list[TxRecord], config: RulesConfig = DEFAULT_CONFIG):
    bands, nights = defaultdict(list), defaultdict(list)
    for tx in records:
        if tx.sender == tx.receiver:
            continue
        if config.night_start_hour <= tx.ts.hour < config.night_end_hour:
            nights[tx.sender].append(tx)
        for limit in config.structuring_thresholds:
            if limit * (1 - config.structuring_band_ratio) <= tx.amount < limit:
                bands[tx.sender, tx.receiver, limit].append(tx)
    for (sender, receiver, limit), rows in bands.items():
        for group, total in _windows(rows, config.structuring_window_hours * HOUR_NS,
                                     config.structuring_min_count):
            yield _group(RULE_STRUCTURING, config.structuring_score, group, sender,
                         f"Переводов на {receiver} чуть ниже {format_amount(limit)} ₸ — "
                         f"{len(group)}, всего {format_amount(total)} ₸.")
    for sender, rows in nights.items():
        for group, total in _windows(rows, config.night_burst_window_minutes * MINUTE_NS,
                                     config.night_burst_min_tx, config.night_burst_min_total):
            yield _group(RULE_NIGHT_BURST, config.night_burst_score, group, sender,
                         f"Ночных переводов — {len(group)} на {format_amount(total)} ₸.")


def detect_turnover(records: list[TxRecord], config: RulesConfig, matched: set[str]):
    incoming, _, outgoing, times = _index_by_account(records)
    eps = config.transit_ratio_epsilon
    used_near = set()
    for account, arrivals in incoming.items():
        if account not in times:
            continue
        stamps, rows = times[account], outgoing[account]
        for tx in arrivals:
            start = bisect_right(stamps, tx.ts_ns)
            if tx.tx_id not in matched and tx.amount >= config.transit_min_incoming_amount:
                left = bisect_left(stamps, tx.ts_ns + config.near_transit_min_minutes * MINUTE_NS)
                right = bisect_right(stamps, tx.ts_ns + config.near_transit_max_minutes * MINUTE_NS)
                for out in rows[left:right]:
                    if out.receiver == tx.sender or out.tx_id in used_near:
                        continue
                    ratio = out.amount / tx.amount
                    if config.transit_min_ratio - eps <= ratio <= config.transit_max_ratio + eps:
                        pause = (out.ts_ns - tx.ts_ns) / MINUTE_NS
                        yield _group(NEAR_TRANSIT, config.near_base, [tx, out], account,
                                     f"пауза {pause:g} мин (порог {config.transit_window_minutes} мин), "
                                     f"отправлено {ratio:.1%} из {format_amount(tx.amount)} ₸.")
                        used_near.add(out.tx_id)
                        break
            if tx.tx_id not in matched and tx.amount >= config.split_transit_min_incoming_amount:
                end = bisect_right(stamps, tx.ts_ns + config.split_transit_window_minutes * MINUTE_NS)
                forwards = [r for r in rows[start:end] if r.receiver != tx.sender]
                count = len(forwards)
                ordinary = config.split_transit_min_out_count <= count <= config.split_transit_max_out_count
                if ordinary or count in config.near_split_counts:
                    total = sum(r.amount for r in forwards)
                    ratio = total / tx.amount
                    if config.split_transit_min_ratio - eps <= ratio <= config.split_transit_max_ratio + eps:
                        if not ordinary:
                            yield _group(NEAR_SPLIT, config.near_base, [tx, *forwards], account,
                                         f"{count} частей (лимит {config.split_transit_max_out_count}), "
                                         f"отправлено {ratio:.1%} из {format_amount(tx.amount)} ₸.")
                        else:
                            yield _group(RULE_SPLIT_TRANSIT, config.split_transit_score,
                                         [tx, *forwards], account,
                                         f"От {tx.sender} получено {format_amount(tx.amount)} ₸, "
                                         f"далее {len(forwards)} переводами отправлено "
                                         f"{format_amount(total)} ₸ ({ratio:.1%}).")
            if tx.amount < config.new_account_min_in_amount:
                continue
            end = bisect_right(stamps, tx.ts_ns + config.new_account_window_hours * HOUR_NS)
            young = [r for r in rows[start:end] if r.age_days < config.new_account_max_days]
            total = sum(r.amount for r in young)
            if young and total / tx.amount >= config.new_account_min_out_ratio:
                yield _group(RULE_NEW_ACCOUNT_VELOCITY, config.new_account_score,
                             [tx, *young], account,
                             f"Возраст {young[0].age_days} дн. Из {format_amount(tx.amount)} ₸ "
                             f"от {tx.sender} отправлено {format_amount(total)} ₸ "
                             f"({total / tx.amount:.1%}).")


def _new_account_findings(records: list[TxRecord], findings: list[RuleFinding],
                          config: RulesConfig, alerts: set[str]):
    """Уточняем оборот только по уже найденным тревогам и фактическим переводам."""
    active = {name for f in findings if f.rule_id in ALERT_RULES for name in f.involved_accounts}
    by_id = {r.tx_id: r for r in records}
    _, _, outgoing, times = _index_by_account(records)
    window = int(config.new_account_window_hours * HOUR_NS)

    def forwarded(payment: TxRecord) -> bool:
        stamps = times.get(payment.receiver, ())
        start = bisect_right(stamps, payment.ts_ns)
        end = bisect_right(stamps, payment.ts_ns + window)
        # Индекс уже исключает самопереводы. Возвраты отправителю не учитываем.
        total = sum(r.amount for r in outgoing.get(payment.receiver, ())[start:end]
                    if r.receiver != payment.sender)
        return total >= config.new_account_min_out_ratio * payment.amount

    for f in findings:
        if f.rule_id != RULE_NEW_ACCOUNT_VELOCITY:
            yield f
            continue
        incoming, *payments = (by_id[tid] for tid in f.transaction_ids)
        recipients = {r.receiver for r in payments}
        count = len(recipients)
        if count >= 2:
            noun = "счёта" if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14) else "счетов"
            destination = f"на {count} разных {noun}"
        elif recipients & active:
            destination = "на счёт, участвующий в обороте по правилу высокого риска"
        elif any(forwarded(r) for r in payments):
            destination = (f"на счёт, переславший дальше не менее {config.new_account_min_out_ratio:.0%} "
                           f"за {config.new_account_window_hours:g} ч")
        else:
            yield f
            continue
        total = sum(r.amount for r in payments)
        reason = (f"Новый счёт {incoming.receiver} ({payments[0].age_days} дн.) быстро вывел "
                  f"{format_amount(total)} ₸ ({total / incoming.amount:.0%}) {destination}.")
        # Для уже отмеченных операций сохраняем прежнее пояснение без второй базы.
        strong = tuple(tid for tid in f.transaction_ids if tid in alerts)
        if strong:
            yield replace(f, transaction_ids=strong)
        yield replace(f, rule_id=NEAR_NEW_ACCOUNT, rule_name=RULE_LABELS[NEAR_NEW_ACCOUNT],
                      score=config.near_base, reason=reason)


def run_all_rules(
    df: pd.DataFrame,
    config: RulesConfig = DEFAULT_CONFIG,
) -> list[RuleFinding]:
    """Запускает все основные и вспомогательные правила на DataFrame транзакций."""
    if df.empty:
        return []
    records = _build_records(df)
    findings: list[RuleFinding] = []
    transit = detect_transit(records, config)
    findings.extend(transit)
    matched = {tid for chain in transit for tid in chain.transaction_ids[:-1]}
    findings.extend(detect_series(records, config))
    findings.extend(detect_turnover(records, config, matched))
    findings.extend(detect_cycles(records, config))
    findings.extend(detect_split_collect(records, config))
    findings.extend(detect_collect_withdraw(records, config))
    findings.extend(detect_young_accounts(records, config))
    findings.extend(detect_night_transactions(records, config))
    findings.extend(_amount_findings(records, config))
    alerts = {tid for f in findings if f.rule_id in ALERT_RULES for tid in f.transaction_ids}
    result = []
    for finding in _new_account_findings(records, findings, config, alerts):
        if finding.is_near:
            remaining = tuple(t for t in finding.transaction_ids if t not in alerts)
            if not remaining:
                continue
            finding = replace(finding, transaction_ids=remaining)
        result.append(finding)
    return result
