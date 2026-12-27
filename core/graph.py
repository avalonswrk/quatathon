"""Локальный граф переводов для встраивания в Streamlit."""

from __future__ import annotations

from collections import Counter
from math import cos, sin, tau

import networkx as nx
import pandas as pd
from pyvis.network import Network

from core.config import DEFAULT_CONFIG
from core.rules import format_amount, format_dt

FOCUS = "#087873"
CHAIN = "#d14d34"


def _network(transactions: pd.DataFrame) -> nx.MultiDiGraph:
    graph = nx.MultiDiGraph()
    for tx in transactions.itertuples(index=False):
        graph.add_edge(
            tx.sender_account, tx.receiver_account, key=tx.transaction_id,
            amount=tx.amount, timestamp=tx.timestamp,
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
        if len(layers) == 3 and len(layers[0]) == len(layers[-1]) == 1:
            return {n: (round((i - (len(layer) - 1) / 2) * 155), (j - 1) * 145)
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
    for node, (x, y) in positions.items():
        border = FOCUS if node == account else CHAIN if node in marked else "#a5b9c9"
        bg = FOCUS if node == account else "#fff4ef" if node in marked else "#ffffff"
        net.add_node(
            ids[node], label=node if len(node) <= 15 else node[:6] + "…" + node[-6:],
            x=x, y=y, shape="box", borderWidth=2 if node == account else 1.3,
            color={"background": bg, "border": border, "highlight": {"background": bg, "border": border}},
            font={"color": "#ffffff" if node == account else "#142e48", "size": 14},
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
        details.append(f"{key} · {format_dt(attrs['timestamp'])} · {u} → {v} · {amount}")
        net.add_edge(
            ids[u], ids[v], id=i, label=amount, width=2.6 if active else 1.4,
            color={"color": CHAIN if active else "#95aebf", "highlight": CHAIN if active else "#385974"},
            font={"color": "#a6311f" if active else "#405e76", "size": 13},
            smooth=False if not offset else {
                "type": "curvedCW" if offset > 0 else "curvedCCW",
                "roundness": abs(offset) * 1.3 / counts[pair],
            },
        )
    return net.templateEnv.from_string(_TEMPLATE).render(
        nodes=net.nodes, edges=net.edges, accounts=list(ids), details=details,
        marked=sorted(ids[n] for n in marked) if len(marked) < len(graph) else [],
    )


# Штатный шаблон PyVis подключает Bootstrap из сети даже в режиме in_line.
# Берём vis-network прямо из PyVis. Поля CSV передаются через tojson и textContent.
_TEMPLATE = """
<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="author" content="всеmogущие · quatathon">
<!-- vsmg:cbe58f5b69a2 -->
<style>
body {margin:0;background:#f6f9fc;color:#395873;font:13px/1.4 system-ui,sans-serif}
#graph {height:calc(100vh - 95px)}
nav {display:flex;gap:5px;justify-content:center;padding:6px 0}
button {border:1px solid #cad9e3;color:#142e48;background:white;border-radius:8px;
  min-width:38px;height:38px;font:inherit;cursor:pointer;touch-action:manipulation}
button:hover {background:#e4f4f1}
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
<div id="info" aria-live="polite">Нажмите на стрелку, чтобы увидеть перевод</div>
<script>
const el = id => document.getElementById(id);
const accounts = {{ accounts | tojson }}, details = {{ details | tojson }};
const data = {
  nodes: {{ nodes | tojson }}, edges: {{ edges | tojson }}
};
let network = null;
let fittedOnce = false;
let scaledNarrow = false;
function initAndFit() {
  const box = el("graph");
  const rect = box.getBoundingClientRect();
  if (rect.width < 40 || rect.height < 40) return;
  if (!scaledNarrow && rect.width < 440) {
    scaledNarrow = true;
    for (const node of data.nodes) {
      node.x *= 0.72;
      node.y *= 1.08;
      node.font.size = 16;
    }
    for (const edge of data.edges) edge.font.size = 15;
  }
  if (!network) {
    network = new vis.Network(box, data, {
      physics:false, layout:{improvedLayout:false},
      nodes:{margin:7,shapeProperties:{borderRadius:7},font:{face:"Arial"}},
      edges:{arrows:{to:{enabled:true,scaleFactor:0.64}},
             font:{face:"Arial",background:"#f6f9fc",strokeWidth:0}},
      interaction:{selectConnectedEdges:false}
    });
    const hint = el("info").textContent;
    network.on("click", ({nodes, edges}) => {
      el("info").textContent = nodes.length ? "Счёт " + accounts[nodes[0]]
        : edges.length ? details[edges[0]] : hint;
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
