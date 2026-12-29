"""Охват, направление и подсветка графа переводов."""

import json
from html import unescape

import pytest

from core.graph import (
    CHAIN, FOCUS, RISK_COLORS, _neighborhood, account_histories, render_graph, risk_color,
)
from tests.conftest import make_df, make_tx


def test_neighborhood_respects_depth_but_keeps_edge_direction() -> None:
    df = make_df([
        make_tx("in", "2026-01-01 12:00", "A", "B", 100),
        make_tx("out", "2026-01-01 12:01", "B", "C", 90),
        make_tx("second", "2026-01-01 12:02", "C", "D", 80),
        make_tx("third", "2026-01-01 12:03", "D", "E", 70),
        make_tx("other", "2026-01-01 12:04", "F", "G", 60),
    ])
    assert set(_neighborhood(df, "B", 1).edges(keys=True)) == {
        ("A", "B", "in"), ("B", "C", "out"),
    }
    assert set(_neighborhood(df, "B", 2)) == {"A", "B", "C", "D"}
    assert render_graph(df, "B", 2) == render_graph(df.iloc[::-1], "B", 2)
    with pytest.raises(ValueError, match="шага"):
        _neighborhood(df, "B", 3)
    with pytest.raises(ValueError, match="нет"):
        _neighborhood(df, "missing", 1)


def test_highlighting_is_per_operation_even_for_parallel_transfers() -> None:
    df = make_df([
        make_tx("first", "2026-01-01 12:00", "A", "B", 120_000),
        make_tx("later", "2026-01-01 12:01", "A", "B", 50_000),
        make_tx("back", "2026-01-01 12:02", "B", "A", 200),
    ])
    html = render_graph(df, "B", highlight_ids=("first",))
    script = html.rsplit("<script>", 1)[1]
    nodes, _ = json.JSONDecoder().raw_decode(script.split("nodes: ", 1)[1])
    edges, _ = json.JSONDecoder().raw_decode(script.split("edges: ", 1)[1])
    assert [n["label"] for n in nodes if n["color"]["background"] == FOCUS] == ["B"]
    assert len(edges) == 3 and all(e["arrows"] == "to" for e in edges)
    assert [e["label"] for e in edges if e["color"]["color"] == CHAIN] == ["120 000"]
    assert "first" in script and "01.01.2026 12:00" in script


def test_graph_inline_and_csv_labels_are_escaped(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    label = "</script><div>текст</div>"
    df = make_df([make_tx(label, "2026-01-01 12:00", label, "B", 100)])
    html = render_graph(df, "B")
    assert label not in html
    assert r"\u003c/script\u003e" in html
    assert "<script src=" not in html and "<link " not in html
    assert "new vis.Network" in html
    assert not list(tmp_path.iterdir())


def test_score_boundaries_and_chain_histories() -> None:
    assert [risk_color(n) for n in (0, 39, 40, 69, 70, 84, 85, 99)] == [
        c for color in RISK_COLORS for c in (color, color)]
    df = make_df([
        make_tx("next", "2026-01-01 12:20", "b", "c", 10),
        make_tx("first", "2026-01-01 12:00", "a", "b", 15),
        make_tx("other", "2026-01-01 12:10", "d", "b", 5),
        make_tx("unrelated", "2026-01-01 12:10", "f", "g", 5),
        make_tx("self", "2026-01-01 12:00", "b", "b", 9),
    ])
    df["risk_score"] = [39, 85, 45, 25, 0]
    histories = account_histories(df)
    assert [s.split(" · ")[1] for s in histories["b"]] == ["first", "self", "other", "next"]
    histories["a"].append('"><script>danger</script>')
    html = render_graph(df, "b", highlight_ids=("first", "next"), chain_only=True,
                        account_scores={"a": 70, "b": 40, "c": 0}, histories=histories)
    assert "<script>danger" not in html
    encoded = html.split('data-items="', 1)[1].split('"', 1)[0]
    profiles = json.loads(unescape(encoded))
    assert {p[0] for p in profiles} == {"a", "b", "c"}
    assert next(p[2] for p in profiles if p[0] == "b") == histories["b"]
    script = html.rsplit("<script>", 1)[1]
    nodes, _ = json.JSONDecoder().raw_decode(script.split("nodes: ", 1)[1])
    edges, _ = json.JSONDecoder().raw_decode(script.split("edges: ", 1)[1])
    assert [n["color"]["background"] for n in nodes] == list(reversed(RISK_COLORS[:3]))
    assert [e["color"]["color"] for e in edges] == [RISK_COLORS[3], RISK_COLORS[0]]
    assert "network.selectNodes([nodes[0]], true)" in script
    assert "showHistory(nodes[0])" in script and "line.textContent = text" in script


def test_dark_graph_has_contrasting_critical_nodes_and_arrows():
    frame = make_df([make_tx("x", "2026-01-01 12:00", "a", "b", 200000)])
    frame["risk_score"] = 85
    html = render_graph(frame, "b", theme="dark")
    script = html.rsplit("<script>", 1)[1]
    nodes, _ = json.JSONDecoder().raw_decode(script.split("nodes: ", 1)[1])
    assert all(n["color"]["background"] == "#4D0909" and n["color"]["border"] == "#FFFCF6"
               and n["borderWidthSelected"] == 4 for n in nodes)
    assert 'background:"#030305"' in script and 'outline(ctx.lineWidth + 3)' in script
    assert "<script src=" not in html
