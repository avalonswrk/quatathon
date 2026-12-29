"""Предполагаемый след по времени и сумме. Оценки берём из исходной таблицы."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from dataclasses import dataclass
from decimal import Decimal
from math import fsum
from operator import attrgetter

import pandas as pd


BACKWARD = "Откуда пришли"
FORWARD = "Куда ушли"
BOTH = "Оба"
MAX_ROWS = 50


@dataclass(frozen=True)
class TrailRow:
    step: int
    transaction_id: str
    timestamp: pd.Timestamp
    sender: str
    receiver: str
    amount: float
    pause_minutes: float
    branch: str
    risk_score: int
    rule: str
    parent_id: str | None
    share: float

    @property
    def direction(self) -> str:
        if not self.step:
            return "Старт"
        return FORWARD if self.step > 0 else BACKWARD


@dataclass(frozen=True)
class Trail:
    rows: tuple[TrailRow, ...]
    truncated: bool = False

    def _ends(self, sign: int) -> float:
        # У каждой ветви своя глубина. Берём только её крайние переводы.
        parents = {r.parent_id for r in self.rows if sign * r.step > 0}
        return fsum(r.amount for r in self.rows
                    if sign * r.step >= 0 and r.transaction_id not in parents)

    @property
    def entered(self) -> float:
        """Полные суммы крайних приходов, включая возможный избыток, или старт."""
        return self._ends(-1)

    @property
    def reached(self) -> float:
        """Сумма крайних платежей видимых ветвей, без продолжения — сам старт."""
        return self._ends(1)

    @property
    def forwarded(self) -> float:
        return fsum(r.amount for r in self.rows if r.step == 1)

    def frame(self) -> pd.DataFrame:
        """Хронология. В rows порядок обхода от старта, здесь — календарный."""
        columns = ["Шаг", "Направление", "transaction_id", "Время", "Откуда", "Куда",
                   "Сумма, ₸", "Пауза, мин", "% от старта", "Ветка", "Скор", "Правило"]
        return pd.DataFrame([
            (r.step, r.direction, r.transaction_id, r.timestamp, r.sender, r.receiver,
             r.amount, round(r.pause_minutes, 2), round(100 * r.share, 2), r.branch,
             r.risk_score, r.rule)
            for r in sorted(self.rows, key=attrgetter("timestamp", "transaction_id"))
        ], columns=columns)

    def csv(self) -> bytes:
        def safe(value):
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                return "'" + value
            return value

        return self.frame().map(safe).to_csv(index=False, lineterminator="\r\n").encode("utf-8-sig")


def build_trail(
    transactions: pd.DataFrame,
    transaction_id: str,
    direction: str = BOTH,
    depth: int = 5,
    window_minutes: int = 60,
    min_share: float = 0.05,
    max_rows: int = MAX_ROWS,
) -> Trail:
    """Обход в ширину. На каждом шаге новое окно времени и свой бюджет ветви."""
    if direction not in (BOTH, FORWARD, BACKWARD):
        raise ValueError("Неизвестное направление следа.")
    if not 1 <= depth <= 5 or window_minutes <= 0 or not 0 <= min_share <= 1 or max_rows < 1:
        raise ValueError("Проверьте глубину, окно времени, долю и лимит строк.")
    limit = min(max_rows, MAX_ROWS)
    window = pd.Timedelta(minutes=window_minutes)
    fraction = Decimal(str(min_share))
    incoming, outgoing = defaultdict(list), defaultdict(list)
    start = None
    for tx in transactions.sort_values(["timestamp", "transaction_id"]).itertuples(index=False):
        if tx.sender_account == tx.receiver_account:
            continue
        if tx.transaction_id == transaction_id:
            start = tx
        incoming[tx.receiver_account].append(tx)
        outgoing[tx.sender_account].append(tx)
    if start is None:
        return Trail(())

    def row(tx, step=0, parent=None, branch="Старт"):
        pause = abs((tx.timestamp - parent.timestamp).total_seconds()) / 60 if parent else 0.
        return TrailRow(
            step, tx.transaction_id, tx.timestamp, tx.sender_account, tx.receiver_account,
            float(tx.amount), pause, branch, getattr(tx, "risk_score", 0),
            getattr(tx, "main_rule", "") or ", ".join(getattr(tx, "triggered_rules", [])),
            parent.transaction_id if parent else None, tx.amount / start.amount,
        )

    rows = [row(start)]
    seen = {transaction_id}
    signs = {BOTH: (1, -1), FORWARD: (1,), BACKWARD: (-1,)}[direction]
    queue = deque((rows[0], sign) for sign in signs)
    time_key = attrgetter("timestamp")
    while queue:
        parent, sign = queue.popleft()
        if sign > 0:
            candidates = outgoing[parent.receiver]
            first = bisect_right(candidates, parent.timestamp, key=time_key)
            indices = range(first, len(candidates))
        else:
            candidates = incoming[parent.sender]
            first = bisect_left(candidates, parent.timestamp, key=time_key) - 1
            indices = range(first, -1, -1)

        remaining = Decimal(str(parent.amount))
        minimum = remaining * fraction
        sibling = 0
        for i in indices:
            tx = candidates[i]
            if abs(tx.timestamp - parent.timestamp) > window:
                break
            amount = Decimal(str(tx.amount))
            if tx.transaction_id in seen or amount < minimum:
                continue
            # Назад разрешён последний приход, который покрывает сумму с избытком.
            if sign > 0 and amount > remaining:
                continue
            if len(rows) >= limit:
                return Trail(tuple(rows), truncated=True)
            sibling += 1
            prefix = parent.branch + "." if parent.step else ("В" if sign > 0 else "Н")
            child = row(tx, parent.step + sign, parent, prefix + str(sibling))
            rows.append(child)
            seen.add(tx.transaction_id)
            if abs(child.step) < depth:
                queue.append((child, sign))
            remaining -= amount
            if remaining <= 0:
                break
    return Trail(tuple(rows))
