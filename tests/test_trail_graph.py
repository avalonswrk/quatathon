"""Проигрывание, адаптивное направление и изоляция текста CSV в схеме."""

import re
from xml.etree import ElementTree

from core.graph import RISK_COLORS
from core.trail import build_trail
from core.trail_graph import render_trail_graph
from tests.conftest import make_df, make_tx


def _graphs(rows, count):
    html = render_trail_graph(rows, count)
    return [ElementTree.fromstring(s) for s in re.findall(r"<svg .*?</svg>", html, re.S)]


def test_progress_preserves_layout_and_marks_start_in_each_orientation():
    rows = build_trail(make_df([
        make_tx("before", "2026-11-09 11:30:00", "A", "B", 120000),
        make_tx("start", "2026-11-09 12:00:00", "B", "C", 120000),
        make_tx("later", "2026-11-09 12:10:05", "C", "D", 50000),
        make_tx("other", "2026-11-09 12:11:00", "C", "E", 60000),
    ]), "start").rows
    initial, full = _graphs(rows, 1), _graphs(rows, len(rows))
    assert [x.get("class") for x in full] == ["desktop", "mobile"]
    for first, last in zip(initial, full):
        assert first.get("viewBox") == last.get("viewBox")
        # Счета тоже интерактивны. Считаем только появившиеся переводы.
        assert len(first.findall("g[@data-source]")) == 1
        assert len(last.findall("g[@data-source]")) == 4
        assert "later" not in "".join(first.itertext())
        assert "120 000 ₸" in "".join(first.itertext())
        assert "12:10:05" in "".join(last.itertext())
        assert "+10 мин 5 с" in "".join(last.itertext())
        assert len(last.findall(".//path[@marker-end]")) == 4
        assert first.find("g[@tabindex]/g").get("transform") == last.find("g[@class='start']/g").get("transform")
        coords = {node.findtext("text"): tuple(map(int, re.findall(r"\d+", node.get("transform"))))
                  for node in last.findall("g[@class='account']")}
        axis = 0 if last.get("class") == "desktop" else 1
        assert coords["A"][axis] < coords["B"][axis] < coords["C"][axis] < coords["D"][axis]
        assert coords["D"][1 - axis] != coords["E"][1 - axis]


def test_markup_from_csv_is_only_text():
    bad = '"><script>alert(1)</script>'
    rows = build_trail(make_df([make_tx(bad, "2026-01-01", bad, "B", 500)]), bad).rows
    html = render_trail_graph(rows, 1, theme="dark")
    assert bad not in html and "&lt;script&gt;" in html
    assert '<html lang="ru" class="dark">' in html
    assert html.count("<script>") == 1 and "<script src" not in html
    assert _graphs(rows, 1)[0].findtext("g/title").startswith(bad)
    assert "Нет переводов" in render_trail_graph((), 0)


def test_trail_scores_history_and_keyboard_selection():
    df = make_df([
        make_tx("start", "2026-11-09 12:00", "a", "b", 100),
        make_tx("later", "2026-11-09 12:10", "b", "c", 90),
    ])
    df["risk_score"] = [40, 70]
    rows = build_trail(df, "start").rows
    kwargs = dict(account_scores={"a": 39, "b": 85, "c": 70}, account="b",
                  histories={"a": ["outside"], "b": ["</script>"], "c": ["hidden"]})
    part = render_trail_graph(rows, 1, **kwargs)
    assert "outside" in part and "hidden&quot;" not in part
    assert "&lt;/script&gt;" in part
    full = render_trail_graph(rows, 2, **kwargs)
    assert "hidden&quot;" in full
    assert "event.key === 'Enter'" in full and "showHistory(node.dataset.account)" in full
    for svg in re.findall(r"<svg .*?</svg>", full, re.S):
        root = ElementTree.fromstring(svg)
        paths = root.findall(".//path[@marker-end]")
        assert [p.get("stroke") for p in paths] == list(RISK_COLORS[1:3])
        for p in paths:
            assert p.get("stroke")[1:] in p.get("marker-end")
        button = root.find("g[@aria-pressed='true']")
        assert button.findtext("text") == "b"
        assert RISK_COLORS[-1] in button.find("rect").get("style")
