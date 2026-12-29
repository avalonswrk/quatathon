"""Конфигурация TRACE Lite: колонки и все пороги правил.

Все числовые пороги и веса вынесены сюда, чтобы их можно было
калибровать после проверки на реальных данных без правок логики правил.
"""

from __future__ import annotations

from dataclasses import dataclass

REQUIRED_COLUMNS: tuple[str, ...] = (
    "transaction_id",
    "timestamp",
    "sender_account",
    "receiver_account",
    "amount",
    "channel",
    "city",
    "sender_account_age_days",
)

# Приближённые центры городов (широта, долгота), градусы.
# https://your-online.ru/coordinates/kz
CITY_COORDS = {
    "актобе": (50.2797, 57.2072), "алматы": (43.25, 76.9167),
    "астана": (51.1801, 71.446), "атырау": (47.1167, 51.8833),
    "караганда": (49.8019, 73.1021), "костанай": (53.2144, 63.6246),
    "кызылорда": (44.8528, 65.5092), "павлодар": (52.2833, 76.9667),
    "петропавловск": (54.8667, 69.15), "семей": (50.4268, 80.2667),
    "тараз": (42.9, 71.3667), "туркестан": (43.2973, 68.2517),
    "уральск": (51.2333, 51.3667), "усть-каменогорск": (49.9714, 82.6059),
    "шымкент": (42.3, 69.6),
}

# Уровни риска
RISK_LEVEL_HIGH = "высокий"
RISK_LEVEL_MEDIUM = "средний"
RISK_LEVEL_LOW = "низкий"

# Коды основных и вспомогательных правил
RULE_IMPOSSIBLE_TRAVEL = "impossible_travel"
RULE_AMOUNT_SPIKE = "amount_spike"
AMOUNT_BASED_RULES = frozenset({RULE_IMPOSSIBLE_TRAVEL, RULE_AMOUNT_SPIKE})
RULE_STRUCTURING = "structuring"
RULE_NIGHT_BURST = "night_burst"
RULE_SPLIT_TRANSIT = "split_transit"
RULE_NEW_ACCOUNT_VELOCITY = "new_account_velocity"
RULE_TRANSIT = "transit"
RULE_CYCLE = "cycle"
RULE_SPLIT_COLLECT = "split_collect"
RULE_COLLECT_WITHDRAW = "collect_withdraw"
RULE_YOUNG_ACCOUNT = "young_account"
RULE_NIGHT_TIME = "night_time"
RULE_AMOUNT_ANOMALY = "amount_anomaly"

NEAR_TRANSIT = "near_transit"
NEAR_COLLECT = "near_collect_withdraw"
NEAR_SPLIT = "near_split_transit"
NEAR_NEW_ACCOUNT = "near_new_account_velocity"
NEAR_RULES = frozenset({NEAR_TRANSIT, NEAR_COLLECT, NEAR_SPLIT, NEAR_NEW_ACCOUNT})

RULE_LABELS: dict[str, str] = {
    NEAR_NEW_ACCOUNT: "Быстрый вывод с нового счёта",
    NEAR_TRANSIT: "Почти транзит",
    NEAR_COLLECT: "Почти сбор и вывод",
    NEAR_SPLIT: "Почти транзит с дроблением",
    RULE_IMPOSSIBLE_TRAVEL: "Невозможное перемещение",
    RULE_AMOUNT_SPIKE: "Резкий выброс суммы",
    RULE_STRUCTURING: "Ниже порога",
    RULE_NIGHT_BURST: "Ночная серия",
    RULE_SPLIT_TRANSIT: "Транзит с дроблением",
    RULE_NEW_ACCOUNT_VELOCITY: "Быстрый оборот нового счёта",
    RULE_TRANSIT: "Транзит",
    RULE_CYCLE: "Круг",
    RULE_SPLIT_COLLECT: "Дробление и сборка",
    RULE_COLLECT_WITHDRAW: "Сбор и вывод",
    RULE_YOUNG_ACCOUNT: "Молодой счёт",
    RULE_NIGHT_TIME: "Ночной перевод",
    RULE_AMOUNT_ANOMALY: "Необычно крупная сумма для счёта",
}

ALERT_RULES: frozenset[str] = frozenset(
    {
        *AMOUNT_BASED_RULES,
        RULE_STRUCTURING,
        RULE_NIGHT_BURST,
        RULE_SPLIT_TRANSIT,
        RULE_TRANSIT,
        RULE_CYCLE,
        RULE_SPLIT_COLLECT,
        RULE_COLLECT_WITHDRAW,
    }
)


# Для совместимости со списками поведенческих правил. Базу 70 даёт только ALERT_RULES.
MAIN_RULES = ALERT_RULES | {RULE_NEW_ACCOUNT_VELOCITY}


@dataclass(frozen=True)
class RulesConfig:
    """Пороги, окна времени и баллы для правил выявления и скоринга."""

    # --- Транзит ---
    # Счёт получил >= 100 000 и за 60 минут отправил 85–100% дальше.
    transit_min_incoming_amount: float = 100_000.0
    transit_window_minutes: int = 60
    transit_min_ratio: float = 0.85
    transit_max_ratio: float = 1.00
    transit_ratio_epsilon: float = 1e-9
    transit_score: int = 75

    # --- Круг ---
    # Возврат на исходный счёт за 2–5 переводов в пределах 48 часов,
    # по порядку времени, каждый перевод >= 50 000.
    cycle_min_hops: int = 2
    cycle_max_hops: int = 5
    cycle_window_hours: float = 48.0
    cycle_min_amount: float = 50_000.0
    cycle_score: int = 75
    cycle_max_results_per_start_edge: int = 50

    # --- Дробление и сборка ---
    # Отправитель разделил деньги минимум на 3 посредников,
    # и они за 2 часа переслали их одному получателю.
    split_collect_min_intermediaries: int = 3
    split_collect_window_hours: float = 2.0
    split_collect_min_leg_amount: float = 0.0
    split_collect_min_forward_ratio: float = 0.70
    split_collect_max_forward_ratio: float = 1.05
    split_collect_score: int = 80

    # --- Сбор и вывод ---
    # Минимум 8 разных отправителей за 48 часов,
    # затем за 24 часа уходит от 80% полученного.
    collect_withdraw_min_senders: int = 8
    collect_withdraw_in_window_hours: float = 48.0
    collect_withdraw_out_window_hours: float = 24.0
    collect_withdraw_min_out_ratio: float = 0.80
    collect_withdraw_score: int = 70

    # Только одна пара счетов и один порог в серии.
    structuring_thresholds: tuple[float, ...] = (50_000., 100_000., 500_000., 1_000_000.)
    structuring_band_ratio: float = 0.05
    structuring_min_count: int = 3
    structuring_window_hours: float = 24.0
    structuring_score: int = 70

    # Ночная серия сама даёт базу 70, ночное время входит в контекст.
    night_burst_min_tx: int = 4
    night_burst_window_minutes: int = 30
    night_burst_min_total: float = 100_000.
    night_burst_score: int = 60

    split_transit_min_incoming_amount: float = 100_000.
    split_transit_window_minutes: int = 60
    split_transit_min_out_count: int = 2
    split_transit_max_out_count: int = 6
    split_transit_min_ratio: float = 0.85
    split_transit_max_ratio: float = 1.00
    split_transit_score: int = 75

    new_account_max_days: int = 30
    new_account_min_in_amount: float = 100_000.
    new_account_min_out_ratio: float = 0.60
    new_account_window_hours: float = 24.
    new_account_score: int = 60
    community_min_size: int = 3

    # Оба правила используют медиану остальных переводов отправителя.
    amount_history_min_count: int = 3
    travel_speed_kmh: float = 900.
    travel_min_multiplier: float = 2.
    travel_score: int = 75
    spike_min_amount: float = 100_000.
    spike_min_multiplier: float = 10.
    spike_payer_limit: int = 10
    spike_score: int = 70

    # --- Вспомогательные ---
    young_account_max_days: int = 30
    young_account_score: int = 10

    # Ночь: [00:00, 05:00) — то есть часы 0, 1, 2, 3, 4.
    night_start_hour: int = 0
    night_end_hour: int = 5
    night_score: int = 10

    # Аномальная сумма: сравнение с медианой остальных исходящих переводов счёта.
    anomaly_min_history: int = 3
    anomaly_amount_multiplier: float = 3.0
    anomaly_min_amount: float = 0.0
    anomaly_score: int = 15

    # TRACE Lite 2. Пороги FIFO и расчёта сигналов.
    flow_hours: float = 24.0
    hot_hours: float = 3.0
    flow_link_share: float = 0.05
    heat_half_life_minutes: float = 60.0
    path_decay: float = 0.7
    size_floor: float = 10_000.
    size_decades: float = 2.
    new_recipient_min_amount: float = 100_000.
    prior_size: int = 3
    burst_minutes: int = 30
    burst_excess: float = 3.
    history_mad_scale: float = 3 * 1.4826
    history_min_log_range: float = 1.

    # Жар и путь отражают движение денег. Размер и новизна частично
    # пересекаются с ними, контекст сам по себе даёт самый слабый вклад.
    signal_weights: tuple[tuple[str, float], ...] = (
        ("Жар", 0.42),
        ("Размер", 0.12),
        ("Путь", 0.35),
        ("История", 0.24),
        ("Новый получатель", 0.10),
        ("Всплеск", 0.16),
        ("География", 0.16),
        ("Контекст", 0.08),
    )
    alert_base: int = 70
    near_base: int = 45
    near_transit_min_minutes: int = 61
    near_transit_max_minutes: int = 75
    near_collect_min_senders: int = 6
    near_split_counts: tuple[int, ...] = (7, 8)

    # --- Скоринг ---
    score_min: int = 0
    score_max: int = 99
    high_risk_threshold: int = 70
    medium_risk_threshold: int = 40
    max_reasons: int = 3


DEFAULT_CONFIG = RulesConfig()

# Build fingerprint: vsmg-cbe58f5b69a2
