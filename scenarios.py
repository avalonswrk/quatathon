"""Независимые вымышленные переводы и проверка стандартных настроек PRISM (Призма)."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from statistics import median
from typing import Iterator

from core.config import DEFAULT_CONFIG, REQUIRED_COLUMNS
from core.load import load_transactions
from core.score import analyze_transactions


REPORT = Path(__file__).parent / "docs" / "scenarios.md"
# Одинаковые масштабы в каждой группе. Суммы делятся на части без округления.
AMOUNTS = (168_000, 280_000, 504_000)


@dataclass(frozen=True)
class Scenario:
    key: str
    title: str
    expected: bool  # Нужна ручная проверка каждой операции по замыслу сценария.
    volume: int
    # Минуты от полуночи, роли отправителя и получателя, сумма, возраст отправителя.
    transfers: tuple[tuple[int, str, str, int, int], ...]

    @property
    def name(self) -> str:
        return f"{self.key}-{self.volume}"

    def csv(self) -> bytes:
        stream = StringIO()
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(REQUIRED_COLUMNS)
        for i, (minute, source, target, amount, age) in enumerate(self.transfers, 1):
            time = datetime(2026, 11, 1) + timedelta(minutes=minute)
            writer.writerow((f"{self.name}-{i:02}", time, source, target, amount,
                             "mobile", "Актобе", age))
        return stream.getvalue().encode("utf-8-sig")


def generate_scenarios() -> Iterator[Scenario]:
    """Ожидания заданы до запуска правил, без чтения демонстрационных операций."""
    for amount in AMOUNTS:
        receipt = (600, "source", "middle", amount, 365)

        def relay(minutes: int, percent: int = 95):
            return receipt, (600 + minutes, "middle", "end", amount * percent // 100, 365)

        yield Scenario("noise", "1. Шум · дневная покупка", False, amount,
                       ((600, "buyer", "store", amount // 70, 365),))
        yield Scenario("weak", "2. Слабые признаки · покупка ночью с нового счёта", False, amount,
                       ((120, "buyer", "store", amount // 70, 7),))
        yield Scenario("near", "3. Частичная оплата заказа · 70% прихода", False, amount,
                       relay(20, 70))
        yield Scenario("clear", "4. Явная схема · вывод 95% за 20 минут", True, amount,
                       relay(20))
        yield Scenario("combined", "5. Несколько признаков · ночная цепочка новых счетов",
                       True, amount, (
                           (120, "source", "first", amount, 7),
                           (123, "first", "second", amount * 95 // 100, 7),
                           (126, "second", "end", amount * 90 // 100, 7),
                       ))
        for delay in (60, 61):
            yield Scenario(f"delay{delay}", f"Вывод 95% за {delay} мин", True, amount,
                           relay(delay))
        for count in (8, 7):
            incoming = tuple((600 + i, f"payer-{i}", "pool", amount // count, 365)
                             for i in range(count))
            transfers = incoming + ((630, "pool", "end", amount * 90 // 100, 365),)
            yield Scenario(f"pool{count}", f"Сбор от {count} человек и вывод 90%",
                           True, amount, transfers)
            if count == 8:
                # Те же переводы с другим назначением, которого нет в колонках CSV.
                yield Scenario("tickets", "Контроль · друзья собрали деньги на билеты",
                               False, amount, transfers)
        for count, label in ((3, "3 части"), (7, "7 частей")):
            parts = tuple((605 + i, "middle", f"target-{i}", amount * 90 // (100 * count), 365)
                          for i in range(count))
            yield Scenario(f"split{count}", f"Дробление 90% на {label}",
                           True, amount, (receipt,) + parts)
        yield Scenario("payroll", "Контроль · дневные выплаты сотрудникам", False, amount, tuple(
            (600 + i, "company", f"employee-{i}", amount, 365) for i in range(12)
        ))
        yield Scenario("shop", "Контроль · покупки в магазине", False, amount, tuple(
            (600 + i, f"buyer-{i}", "store", amount // 70, 365) for i in range(12)
        ))


def build_report(csv_dir: Path | None = None) -> str:
    """Каждый пример проходит тот же загрузчик и расчёт, что и файл в приложении."""
    if csv_dir is not None:
        csv_dir.mkdir(parents=True, exist_ok=True)
    limit = DEFAULT_CONFIG.high_risk_threshold
    groups: dict[str, list[tuple[Scenario, list[int]]]] = {}
    for case in generate_scenarios():
        data = case.csv()
        if csv_dir is not None:
            (csv_dir / f"{case.name}.csv").write_bytes(data)
        scores = analyze_transactions(load_transactions(data).df).transactions.risk_score.tolist()
        groups.setdefault(case.key, []).append((case, scores))

    lines = [
        "# PRISM (Призма) — проверка на вымышленных переводах",
        "",
        "Запустите `python scenarios.py` из корня проекта. Команда `python scenarios.py --csv examples` "
        "также запишет примеры для загрузки по одному в браузер. "
        "Например, `examples/delay61-168000.csv` содержит два перевода с паузой 61 минуту.",
        "",
        "Каждую ситуацию проверяем отдельно в трёх масштабах. Базовые суммы — "
        "168 000, 280 000 и 504 000 ₸. Сумма небольшой покупки равна 1/70 базовой суммы. "
        "История и общая статистика между файлами не переносятся.",
        "",
        f"Тревога означает скор от {limit}. В таблице приведены баллы всех операций группы. "
        "В столбце «Проверять» указано заранее заданное ожидание для каждой операции файла.",
        "",
        "| Сценарий | Проверять | Мин. | Медиана | Макс. | Тревог / операций |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    ordinary, flagged = [], []
    for examples in groups.values():
        case = examples[0][0]
        scores = [s for _, run in examples for s in run]
        hits = sum(s >= limit for s in scores)
        expected = "да" if case.expected else "нет"
        lines.append(f"| {case.title} (`{case.key}`) | {expected} | {min(scores)} | "
                     f"{median(scores):g} | {max(scores)} | {hits} / {len(scores)} |")
        (flagged if case.expected else ordinary).extend(run for _, run in examples)

    lines.extend([
        "",
        "## Расхождения с замыслом",
        "",
        "| Единица проверки | Ложные тревоги / обычные | Пропуски / требующие проверки |",
        "| --- | ---: | ---: |",
    ])
    for label, negatives, positives in (
        ("Операции", [s for run in ordinary for s in run], [s for run in flagged for s in run]),
        ("Файлы", list(map(max, ordinary)), list(map(max, flagged))),
    ):
        fp = sum(s >= limit for s in negatives)
        fn = sum(s < limit for s in positives)
        lines.append(f"| {label} | {fp} / {len(negatives)} | {fn} / {len(positives)} |")
    lines.extend([
        "",
        "Файл считается отмеченным, если хотя бы одна операция достигла порога. "
        "Частичные пропуски видны в строке «Операции».",
        "",
        "У сбора на билеты и сбора от восьми человек одинаковые суммы, участники и времена. "
        "Их отличает только замысел, поэтому без уточнения назначения платежа возможна ложная тревога. "
        "При задержке 61 минуту, семи плательщиках или семи частях намерение в примере сохраняется, "
        "и операции попадают в диапазон «почти схемы» 45–69. В счётчик тревог от 70 они не входят.",
        "",
        "Эти доли характеризуют только заданные сценарии. Оценить по ним точность на разметке жюри нельзя.",
    ])
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, metavar="ПАПКА", help="сохранить отдельные CSV примеров")
    args = parser.parse_args()
    REPORT.write_text(build_report(args.csv), encoding="utf-8")
    print("Создан docs/scenarios.md")
