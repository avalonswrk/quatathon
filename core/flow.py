"""Однократное распределение поступлений по FIFO для всего файла."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from decimal import Decimal

import pandas as pd

from core.config import DEFAULT_CONFIG, RulesConfig


@dataclass(frozen=True)
class Flow:
    covered: float = 0.
    t_out: float | None = None
    forwarded: float = 0.
    t_next: float | None = None
    length: int = 1
    retained: float = 1.
    previous: tuple[str, ...] = ()
    following: tuple[str, ...] = ()
    # Доля связи относительно большей из двух сумм. Порог только для графа.
    links: tuple[tuple[str, float], ...] = ()


@dataclass
class _Lot:
    amount: Decimal
    time: pd.Timestamp
    spent: Decimal = Decimal(0)
    previous: list[tuple[str, Decimal, pd.Timedelta]] = field(default_factory=list)
    following: list[str] = field(default_factory=list)
    links: list[tuple[str, float]] = field(default_factory=list)
    # Сумма × время в наносекундах для взвешенного среднего без округления долей.
    paid_time: Decimal = Decimal(0)
    received_time: Decimal = Decimal(0)


def _allocate(df: pd.DataFrame, window: pd.Timedelta) -> dict[str, _Lot]:
    queues = defaultdict(deque)
    lots: dict[str, _Lot] = {}
    for row in df.sort_values(["timestamp", "transaction_id"]).itertuples(index=False):
        key = str(row.transaction_id)
        current = lots[key] = _Lot(Decimal(str(row.amount)), row.timestamp)
        if row.sender_account == row.receiver_account:
            continue
        queue = queues[row.sender_account]
        remaining = current.amount
        while queue and remaining:
            source = queue[0]
            lot = lots[source]
            pause = current.time - lot.time
            if pause > window:
                queue.popleft()
                continue
            part = min(remaining, lot.amount - lot.spent)
            remaining -= part
            lot.spent += part
            if lot.spent == lot.amount:
                queue.popleft()

            current.previous.append((source, part, pause))
            lot.following.append(key)
            share = float(part / max(current.amount, lot.amount))
            current.links.append((source, share))
            lot.links.append((key, share))
            current.paid_time += part * pause.value
            lot.received_time += part * pause.value
        queues[row.receiver_account].append(key)
    return lots


def _hot_paths(lots: dict[str, _Lot], hot: pd.Timedelta) -> dict[str, tuple[int, float]]:
    """Разбираем горячие пути от конца к началу, без рекурсии и перебора путей.

    При слиянии в одном платеже сначала идут части наиболее раннего прихода,
    затем следующих, затем сумма без известного источника. При разветвлении
    расходуем этот же порядок. Поэтому обе ветви не могут забрать одну часть.
    """
    # Когда все предыдущие звенья однозначны, достаточно передать вверх только
    # самую длинную часть. На длинной цепочке с убывающей суммой это линейно.
    detailed = set()
    for key, lot in lots.items():
        for source, part, pause in lot.previous:
            if pause < hot and (part < lot.amount or source in detailed):
                detailed.add(key)
                break

    result = {}
    # Сохраняем отрезки (сумма, число переводов) в обратном порядке времени.
    tails = defaultdict(list)
    for key in reversed(lots):
        lot = lots[key]
        pieces = tails.pop(key, [])
        length = max((steps for _, steps in pieces), default=1)
        kept = sum(amount for amount, steps in pieces if steps == length) if pieces else lot.amount
        result[key] = length, float(kept / lot.amount)
        if key not in detailed:
            for source, _, pause in lot.previous:
                if pause < hot:
                    tails[source].append((kept, length + 1))
            continue

        # Быстрые расходы всегда предшествуют медленным. Хвост после них
        # заканчивает путь на текущем звене.
        unused = lot.amount - sum(amount for amount, _ in pieces)
        if unused:
            pieces.insert(0, (unused, 1))
        for source, remaining, pause in lot.previous:
            allocated = []
            while remaining:
                amount, steps = pieces.pop()
                used = min(amount, remaining)
                remaining -= used
                if used < amount:
                    pieces.append((amount - used, steps))
                if pause < hot:
                    allocated.append((used, steps + 1))
            if allocated:
                tails[source].extend(reversed(allocated))
    return result


def compute_flows(df: pd.DataFrame, config: RulesConfig = DEFAULT_CONFIG) -> dict[str, Flow]:
    """При совпадении времени порядок задаёт transaction_id, пауза равна нулю."""
    if df.empty:
        return {}
    lots = _allocate(df, pd.Timedelta(hours=config.flow_hours))
    paths = _hot_paths(lots, pd.Timedelta(hours=config.hot_hours))
    minute = pd.Timedelta(minutes=1).value
    flows = {}
    for key, lot in lots.items():
        funded = sum(part for _, part, _ in lot.previous)
        length, retained = paths[key]
        flows[key] = Flow(
            covered=float(funded / lot.amount),
            t_out=float(lot.paid_time / funded / minute) if funded else None,
            forwarded=float(lot.spent / lot.amount),
            t_next=float(lot.received_time / lot.spent / minute) if lot.spent else None,
            length=length, retained=retained,
            previous=tuple(source for source, _, _ in lot.previous),
            following=tuple(lot.following), links=tuple(lot.links),
        )
    return flows


def connected_ids(
    flows: dict[str, Flow], transaction_id: str, min_share: float = DEFAULT_CONFIG.flow_link_share,
) -> tuple[str, ...]:
    """Компонента значимых связей в обе стороны, в порядке операций файла."""
    if transaction_id not in flows:
        return ()
    seen = {transaction_id}
    queue = deque([transaction_id])
    while queue:
        for other, share in flows[queue.popleft()].links:
            if share >= min_share and other not in seen:
                seen.add(other)
                queue.append(other)
    return tuple(key for key in flows if key in seen)
