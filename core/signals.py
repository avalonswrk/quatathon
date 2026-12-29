"""Непрерывные признаки для ранжирования внутри трёх диапазонов скора."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from math import fsum, log10, log1p, prod
from statistics import median

import pandas as pd

from core.config import CITY_COORDS, DEFAULT_CONFIG, RulesConfig
from core.flow import Flow
from core.rules import MINUTE_NS, HOUR_NS, _build_records, _distance_km


def _clip(x: float) -> float:
    return min(1., max(0., x))


def _blend(local: float, prior: float, count: int, config: RulesConfig) -> float:
    return (count * local + config.prior_size * prior) / (count + config.prior_size)


def _location_scale(values: list[float]) -> tuple[float, float]:
    center = median(values)
    return center, median(abs(value - center) for value in values)


@dataclass
class _History:
    amounts: list[float] = field(default_factory=list)
    recent: deque[int] = field(default_factory=deque)
    recipients: set[str] = field(default_factory=set)
    frequency_sum: int = 0
    city: str = ""
    last_ns: int | None = None


@dataclass(frozen=True)
class Signals:
    values: dict[str, float]
    z: float
    typical: float | None
    observations: int
    flow: Flow

    def contributions(self, points: int) -> dict[str, float]:
        """Разложение уже начисленной надбавки пропорционально -ln(1-wf)."""
        parts = {k: -log1p(-v) for k, v in self.values.items() if v > 0}
        total = fsum(parts.values())
        return {name: points * part / total for name, part in parts.items()} if total else {}


def combine(values: dict[str, float], config: RulesConfig = DEFAULT_CONFIG) -> tuple[dict[str, float], float]:
    """Сначала применяем вес каждого сигнала, затем объединяем без зависимости от порядка."""
    weighted = {name: weight * _clip(values[name]) for name, weight in config.signal_weights}
    return weighted, 1 - prod(1 - v for v in weighted.values())


def rank(z: float, main: bool, config: RulesConfig = DEFAULT_CONFIG, *, near: bool = False) -> int:
    if main:
        return config.alert_base + round((config.score_max - config.alert_base) * z)
    if near:
        return config.near_base + round((config.alert_base - 1 - config.near_base) * z)
    return round((config.alert_base - 1) * z)


def movement(amount: float, flow: Flow, config: RulesConfig = DEFAULT_CONFIG) -> tuple[float, float, float]:
    size = _clip((log10(amount) - log10(config.size_floor)) / config.size_decades)

    def heat(share: float, delay: float | None) -> float:
        return 0. if delay is None else share * 2 ** (-delay / config.heat_half_life_minutes)

    hottest = max(heat(flow.covered, flow.t_out), heat(flow.forwarded, flow.t_next))
    path = (1 - config.path_decay ** (flow.length - 1)) * flow.retained
    return size, size * hottest, path


def compute_signals(
    transactions: pd.DataFrame, flows: dict[str, Flow], config: RulesConfig = DEFAULT_CONFIG,
) -> dict[str, Signals]:
    rows = _build_records(transactions)
    if not rows:
        return {}
    # Фоновая норма всего файла. Личная история строится только по предыдущим переводам.
    ordinary = [log10(r.amount) for r in rows if r.sender != r.receiver]
    center, spread = _location_scale(ordinary) if ordinary else (0., 0.)
    history = defaultdict(_History)
    result = {}
    total_windows = 0
    index = 0
    for row in rows:
        flow = flows[row.tx_id]
        if row.sender == row.receiver:
            # Только собственные признаки строки. Даже фоновые нормы остаются прежними.
            size, _, _ = movement(row.amount, flow, config)
            values = dict.fromkeys(dict(config.signal_weights), 0.)
            values["Размер"] = size
            weighted, z = combine(values, config)
            result[row.tx_id] = Signals(weighted, z, None, 0, flow)
            continue
        h = history[row.sender]
        n = len(h.amounts)
        value = log10(row.amount)
        local, mad = _location_scale(h.amounts) if n else (center, spread)
        baseline = _blend(local, center, n, config)
        scale = _blend(mad, spread, n, config)
        deviation = _clip((value - baseline) / max(config.history_min_log_range,
                                                    scale * config.history_mad_scale))
        while h.recent and row.ts_ns - h.recent[0] > config.burst_minutes * MINUTE_NS:
            h.recent.popleft()
        frequency = len(h.recent) + 1
        expected = _blend(h.frequency_sum / max(1, n), total_windows / index if index else 1,
                          n, config)
        burst = _clip((frequency - expected) / max(config.burst_excess, expected))
        geo = False
        first = CITY_COORDS.get(h.city)
        second = CITY_COORDS.get(row.city.strip().casefold())
        if first and second and h.last_ns is not None and row.ts_ns > h.last_ns:
            hours = (row.ts_ns - h.last_ns) / HOUR_NS
            geo = _distance_km(first, second) / hours > config.travel_speed_kmh

        size, heat, path = movement(row.amount, flow, config)
        new = (n >= config.prior_size and row.receiver not in h.recipients
               and row.amount >= config.new_recipient_min_amount)
        night = config.night_start_hour <= row.ts.hour < config.night_end_hour
        young = row.age_days < config.young_account_max_days
        weighted, z = combine({
            "Жар": heat, "Размер": size, "Путь": path, "История": deviation,
            "Новый получатель": size if new else 0., "Всплеск": burst,
            "География": float(geo), "Контекст": (int(night) + int(young)) / 2,
        }, config)
        result[row.tx_id] = Signals(weighted, z, 10 ** local if n else None, n, flow)
        h.amounts.append(value)
        h.recent.append(row.ts_ns)
        h.frequency_sum += frequency
        index += 1
        total_windows += frequency
        h.recipients.add(row.receiver)
        h.city = row.city.strip().casefold()
        h.last_ns = row.ts_ns
    return result
