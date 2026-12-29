"""Локальный граф переводов для встраивания в Streamlit."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from html import escape
from math import cos, sin, tau

import networkx as nx
import pandas as pd
from pyvis.network import Network

from core.config import DEFAULT_CONFIG
from core.rules import format_amount, format_dt

FOCUS = "#FFFCF6"
CHAIN = "#4D0909"
RISK_COLORS = ("#17764f", "#e6bf25", "#ed822c", CHAIN)


def risk_color(score: int) -> str:
    """Постоянная шкала скора для обоих видов графа."""
    return RISK_COLORS[int(score >= 40) + int(score >= 70) + int(score >= 85)]


def account_histories(transactions: pd.DataFrame) -> dict[str, list[str]]:
    """Лента по каждому счёту, независимо от радиуса и выбранной цепочки."""
    history = defaultdict(list)
    ordered = transactions.sort_values(["timestamp", "transaction_id"])
    for row in ordered.itertuples(index=False):
        text = (f"{row.timestamp:%d.%m.%Y %H:%M:%S} · {row.transaction_id} · "
                f"{row.sender_account} → {row.receiver_account} · {format_amount(row.amount)} ₸")
        if hasattr(row, "risk_score"):
            text += f" · скор {row.risk_score}"
        history[row.sender_account].append(text)
        if row.receiver_account != row.sender_account:
            history[row.receiver_account].append(text)
    return dict(history)


def history_panel(ids, account_scores, histories) -> str:
    """Только показанные счета. Строки из файла никогда не исполняются как HTML."""
    items = [[str(name), int((account_scores or {}).get(name, 0)), (histories or {}).get(name, [])]
             for name in ids]
    encoded = escape(json.dumps(items, ensure_ascii=False), quote=True)
    return f"""
    <aside id="history" hidden data-items="{encoded}">
      <div><strong aria-live="polite"></strong>
        <button type="button" aria-label="Закрыть историю">×</button></div>
      <ol tabindex="0" aria-label="История переводов"></ol>
    </aside>"""


HISTORY_STYLE = """
#history {background:var(--card,#1E2024);border-top:1px solid var(--border,#32353D);
          padding:4px 10px;box-sizing:border-box;height:min(40vh,180px);flex-shrink:0}
#history div {display:flex;align-items:center;justify-content:space-between;gap:4px}
#history strong {overflow-wrap:anywhere;max-height:32px;overflow:auto}
#history button {cursor:pointer;border:1px solid var(--border,#32353D);border-radius:7px;
                 background:transparent;color:inherit;min-width:36px;height:34px;font-size:20px}
#history ol {margin:0;padding:0;list-style:none;overflow:auto;max-height:calc(100% - 34px)}
#history li {font-family:ui-monospace,"Noto Sans Mono",monospace;overflow-wrap:anywhere;padding:5px 1px;border-bottom:1px solid var(--border,#32353D)}
"""


HISTORY_SCRIPT = """
const panel = document.getElementById('history');
const profiles = JSON.parse(panel.dataset.items);
function showHistory(index) {
  const [name, score, rows] = profiles[index];
  panel.querySelector('strong').textContent = 'Счёт ' + name + ' · скор ' + score
    + ' · операций ' + rows.length;
  const list = panel.querySelector('ol');
  list.replaceChildren();
  for (const text of rows) {
    const line = document.createElement('li');
    line.textContent = text;
    list.appendChild(line);
  }
  panel.hidden = false;
  list.scrollTop = 0;
}
panel.querySelector('button').onclick = () => resetSelection();
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && !panel.hidden) resetSelection();
});
"""


def _network(transactions: pd.DataFrame) -> nx.MultiDiGraph:
    graph = nx.MultiDiGraph()
    for tx in transactions.itertuples(index=False):
        graph.add_edge(
            tx.sender_account, tx.receiver_account, key=tx.transaction_id,
            amount=tx.amount, timestamp=tx.timestamp,
            risk_score=getattr(tx, "risk_score", None),
        )
    return graph


def _neighborhood(transactions: pd.DataFrame, account: str, depth: int) -> nx.MultiDiGraph:
    """Расстояние учитывает оба направления, сами переводы остаются направленными."""
    if depth not in (1, 2):
        raise ValueError("Выберите один или два шага от счёта.")
    graph = _network(transactions)
    if account not in graph:
        raise ValueError("Этого счёта нет в загруженных операциях.")
    return nx.ego_graph(graph, account, radius=depth, undirected=True)


def _positions(
    graph: nx.MultiDiGraph, account: str, marked: set[str],
) -> dict[str, tuple[int, int]]:
    """Два кольца без симуляции физики. Внешние узлы тянутся к своим соседям."""
    links = graph.to_undirected(as_view=True)
    first = sorted(set(links[account]) - {account})
    second = set(graph) - set(first) - {account}
    radius = max(145, 16 * len(first))
    angles = {node: tau * (i / len(first) - 0.25) for i, node in enumerate(first)}

    def point(r: int, angle: float) -> tuple[int, int]:
        return round(r * 1.35 * cos(angle)), round(r * sin(angle))

    positions = {account: (0, 0)}
    positions.update({node: point(radius, angle) for node, angle in angles.items()})
    # Сначала размещаем цепочку на ближайших свободных местах второго кольца.
    outer = max(radius + 145, 16 * len(second))
    slot_count = max(8, len(second))
    slots = [tau * (i / slot_count - 0.25) for i in range(slot_count)]
    for node in sorted(second, key=lambda n: (n not in marked, n)):
        neighbors = sorted(set(links[node]) & angles.keys(), key=lambda n: (n not in marked, n))
        target = angles[neighbors[0]]
        angle = max(slots, key=lambda a: cos(a - target))
        slots.remove(angle)
        positions[node] = point(outer, angle)
    return positions


def _chain_positions(graph: nx.MultiDiGraph) -> dict[str, tuple[int, int]]:
    """Целый путь читается сверху вниз, кольцо — по кругу, сбор — вокруг центра."""
    if all(graph.in_degree(n) <= 1 and graph.out_degree(n) <= 1 for n in graph):
        if nx.is_directed_acyclic_graph(graph):
            return {node: (0, 88 * i) for i, node in enumerate(nx.topological_sort(graph))}
        nodes = nx.dfs_preorder_nodes(graph, source=min(graph))
        return {node: (round(160 * sin(tau * i / len(graph))),
                       round(-135 * cos(tau * i / len(graph))))
                for i, node in enumerate(nodes)}
    if nx.is_directed_acyclic_graph(graph):
        layers = list(nx.topological_generations(graph))
        if len(layers[0]) == len(layers[-1]) == 1:
            return {n: (round((i - (len(layer) - 1) / 2) * 230),
                        round((j - (len(layers) - 1) / 2) * 118))
                    for j, layer in enumerate(layers) for i, n in enumerate(sorted(layer))}
    center = max(graph, key=graph.degree)
    if len(set(graph.to_undirected(as_view=True)[center])) == len(graph) - 1:
        return _positions(graph, center, set(graph))
    # Длинный транзит может вернуть деньги на один из пройденных счетов.
    layout = nx.circular_layout(graph, scale=160)
    return {n: (round(x), round(y)) for n, (x, y) in layout.items()}


def render_graph(
    transactions: pd.DataFrame,
    account: str,
    depth: int = 1,
    highlight_ids: tuple[str, ...] = (),
    *,
    chain_only: bool = False,
    theme: str = "dark",
    account_scores: dict[str, int] | None = None,
    histories: dict[str, list[str]] | None = None,
) -> str:
    """Показать окрестность счёта либо целиком одну найденную цепочку."""
    selected = set(highlight_ids)
    if chain_only:
        graph = _network(transactions[transactions.transaction_id.isin(selected)])
    else:
        graph = _neighborhood(transactions, account, depth)
    edges = sorted(graph.edges(keys=True, data=True), key=lambda e: (e[2] in selected, e[2]))
    marked = {n for u, v, key, _ in edges if key in selected for n in (u, v)}
    net = Network(directed=True, cdn_resources="in_line")
    positions = _chain_positions(graph) if chain_only else _positions(graph, account, marked)
    ids = {node: i for i, node in enumerate(positions)}
    if histories is None:
        histories = account_histories(transactions)
    if account_scores is None and "risk_score" in transactions:
        account_scores = {n: 0 for n in ids}
        for u, v, _, attrs in edges:
            for node in (u, v):
                account_scores[node] = max(account_scores[node], attrs["risk_score"])
    for node, (x, y) in positions.items():
        bg = FOCUS if node == account else CHAIN if node in marked else "#1E2024"
        if account_scores is not None:
            bg = risk_color(account_scores.get(node, 0))
        border = FOCUS if bg in (RISK_COLORS[2], CHAIN) else bg
        white = bg not in (FOCUS, RISK_COLORS[1], RISK_COLORS[2])
        net.add_node(
            ids[node], label=node if len(node) <= 15 else node[:6] + "…" + node[-6:],
            x=x, y=y, shape="box", borderWidth=1.8 if bg == CHAIN else 1.3, borderWidthSelected=4,
            color={"background": bg, "border": border, "highlight": {"background": bg, "border": FOCUS}},
            font={"color": FOCUS if white else "#14120e", "size": 14},
        )

    # Разводим параллельные и встречные стрелки, сохраняя отдельные суммы.
    counts = Counter(frozenset((u, v)) for u, v, _, _ in edges)
    seen = Counter()
    details = []
    for i, (u, v, key, attrs) in enumerate(edges):
        pair = frozenset((u, v))
        offset = (seen[pair] - (counts[pair] - 1) / 2) * (1 if u < v else -1)
        seen[pair] += 1
        active = key in selected
        amount = format_amount(attrs["amount"])
        color = CHAIN if active else "#B8B3AA"
        detail = f"{key} · {format_dt(attrs['timestamp'])} · {u} → {v} · {amount} ₸"
        if attrs["risk_score"] is not None:
            color = risk_color(attrs["risk_score"])
            detail += f" · скор {attrs['risk_score']}"
        details.append(detail)
        net.add_edge(
            ids[u], ids[v], id=i, label=amount, width=3.5 if active else 2, selectionWidth=3,
            color={"color": color, "highlight": color, "inherit": False},
            font={"color": FOCUS, "size": 13},
            smooth=False if not offset else {
                "type": "curvedCW" if offset > 0 else "curvedCCW",
                "roundness": abs(offset) * 1.3 / counts[pair],
            },
        )
    return net.templateEnv.from_string(_TEMPLATE).render(
        theme="light" if theme == "light" else "dark",
        nodes=net.nodes, edges=net.edges, initial=ids.get(account), details=details,
        history=history_panel(ids, account_scores, histories),
        history_style=HISTORY_STYLE, history_script=HISTORY_SCRIPT,
        marked=sorted(ids[n] for n in marked) if len(marked) < len(graph) else [],
    )


# Штатный шаблон PyVis подключает Bootstrap из сети даже в режиме in_line.
# Берём vis-network прямо из PyVis. Поля CSV передаются через tojson и textContent.
_TEMPLATE = """
<!doctype html><html lang="ru" class="{{ theme }}"><head><meta charset="utf-8">
<meta name="author" content="всеmogущие · quatathon">
<!-- vsmg:cbe58f5b69a2 -->
<style>
body {margin:0;background:#030305;color:#FFFCF6;font:13px/1.4 "Noto Sans","Segoe UI",sans-serif;color-scheme:dark}
#info {color:#B8B3AA}
#graph {height:calc(100vh - 95px)}
body.reading #graph {height:calc(100vh - 51px - min(40vh,180px))}
body.reading #info {display:none}
{{ history_style | safe }}
nav {display:flex;gap:5px;justify-content:center;padding:6px 0}
button {border:1px solid #32353D;color:#FFFCF6;background:#1E2024;border-radius:8px;
  min-width:38px;height:38px;font:inherit;cursor:pointer;touch-action:manipulation}
button:hover,button:focus-visible {outline:1px solid #FFFCF6}
#more,#less {font-size:21px}
#info {text-align:center;padding:0 8px;overflow:auto;max-height:43px;overflow-wrap:anywhere}
</style>
<script>{% include 'lib/vis-9.1.2/vis-network.min.js' %}
</script></head><body>
<div id="graph" aria-label="Направленный граф переводов"></div>
<nav>
  <button id="more" aria-label="Увеличить">+</button>
  <button id="less" aria-label="Уменьшить">−</button>
  {% if marked %}<button id="chain">К цепочке</button>{% endif %}
  <button id="all">Вписать</button>
</nav>
<div id="info" aria-live="polite">Нажмите на счёт для истории или на стрелку для деталей</div>
{{ history | safe }}
<script>
const el = id => document.getElementById(id);
const initial = {{ initial | tojson }}, details = {{ details | tojson }};
{{ history_script | safe }}
const data = {
  nodes: {{ nodes | tojson }}, edges: {{ edges | tojson }}
};
let network = null;
let fittedOnce = false;
let scaledNarrow = false;
function resizeGraph() {
  const box = el("graph");
  network.setSize(box.clientWidth + "px", box.clientHeight + "px");
  network.redraw();
  network.fit();
}
function resetSelection() {
  const wasOpen = !panel.hidden;
  panel.hidden = true;
  document.body.classList.remove("reading");
  if (initial !== null) network.selectNodes([initial], false);
  else network.unselectAll();
  if (wasOpen) resizeGraph();
}
function initAndFit() {
  const box = el("graph");
  const rect = box.getBoundingClientRect();
  if (rect.width < 40 || rect.height < 40) return;
  if (!scaledNarrow && rect.width < 440) {
    scaledNarrow = true;
    for (const node of data.nodes) {
      node.x *= 0.80;
      node.y *= 1.02;
      node.font.size = 15;
    }
    for (const edge of data.edges) edge.font.size = 14;
  }
  if (!network) {
    network = new vis.Network(box, data, {
      physics:false, layout:{improvedLayout:false},
      nodes:{margin:7,shapeProperties:{borderRadius:7},font:{face:"ui-monospace, Noto Sans Mono, monospace"}},
      edges:{arrows:{to:{enabled:true,scaleFactor:0.64}},
             font:{face:"ui-monospace, Noto Sans Mono, monospace",background:"#030305",strokeWidth:0}},
      interaction:{selectConnectedEdges:false}
    });
    // Для линий и наконечников vis-network используем их же контур.
    // Рисуем кремовую подложку только во время кадра на этом холсте.
    network.on("beforeDrawing", ctx => {
      const stroke = ctx.stroke;
      function outline(width) {
        ctx.save();
        ctx.strokeStyle = "#FFFCF6";
        ctx.lineJoin = "round";
        ctx.lineWidth = width;
        stroke.call(ctx);
        ctx.restore();
      }
      ctx.stroke = function(...args) {
        if (ctx.strokeStyle === "#4d0909") outline(ctx.lineWidth + 3);
        stroke.apply(ctx, args);
      };
      const fill = ctx.fill;
      ctx.fill = function(...args) {
        if (ctx.fillStyle === "#4d0909") outline(3);
        fill.apply(ctx, args);
      };
    });
    network.on("afterDrawing", ctx => {
      delete ctx.stroke;
      delete ctx.fill;
    });
    const hint = el("info").textContent;
    resetSelection();
    network.on("click", ({nodes, edges}) => {
      if (nodes.length) {
        const opening = panel.hidden;
        network.selectNodes([nodes[0]], true);
        document.body.classList.add("reading");
        showHistory(nodes[0]);
        if (opening) resizeGraph();
      } else {
        resetSelection();
        el("info").textContent = edges.length ? details[edges[0]] : hint;
      }
    });
    function zoom(factor) {
      network.moveTo({scale:network.getScale() * factor,position:network.getViewPosition()});
    }
    el("more").onclick = () => zoom(1.35);
    el("less").onclick = () => zoom(1/1.35);
    el("all").onclick = () => network.fit();
    {% if marked %}el("chain").onclick = () => network.fit({nodes:{{ marked | tojson }}});{% endif %}
  }
  if (!fittedOnce) {
    network.setSize(rect.width + "px", rect.height + "px");
    network.redraw();
    network.fit();
    fittedOnce = true;
  }
}
requestAnimationFrame(initAndFit);
if (typeof ResizeObserver !== "undefined") {
  new ResizeObserver(() => {
    if (!fittedOnce) initAndFit();
  }).observe(el("graph"));
}
window.addEventListener("resize", () => {
  if (!fittedOnce) {
    initAndFit();
  } else if (network) {
    const rect = el("graph").getBoundingClientRect();
    if (rect.width >= 40 && rect.height >= 40) {
      network.setSize(rect.width + "px", rect.height + "px");
      network.redraw();
    }
  }
});
</script></body></html>
"""


def detect_communities(transactions: pd.DataFrame) -> list[dict]:
    """Неориентированные связи. Учитываем кратность переводов, порядок стабилен."""
    edges = Counter(tuple(sorted(pair)) for pair in zip(
        transactions.sender_account, transactions.receiver_account) if pair[0] != pair[1])
    if not edges:
        return []
    graph = nx.Graph()
    graph.add_weighted_edges_from((a, b, n) for (a, b), n in sorted(edges.items()))
    groups = sorted(tuple(sorted(g)) for g in nx.community.louvain_communities(graph, seed=42)
                    if len(g) >= DEFAULT_CONFIG.community_min_size)
    membership = {a: i for i, group in enumerate(groups) for a in group}
    stats = [dict(accounts=g, count=0, total=0., max_score=0) for g in groups]
    for row in transactions.itertuples(index=False):
        i = membership.get(row.sender_account)
        if i is not None and i == membership.get(row.receiver_account):
            item = stats[i]
            item["count"] += 1
            item["total"] += row.amount
            item["max_score"] = max(item["max_score"], row.risk_score)
    return sorted(stats, key=lambda item: -item["total"])
