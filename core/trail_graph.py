"""Слоистая схема следа. Прогресс меняет видимость, но не расположение узлов."""

from __future__ import annotations

from collections import defaultdict
from html import escape
from typing import TYPE_CHECKING, Sequence

from core.graph import HISTORY_SCRIPT, HISTORY_STYLE, RISK_COLORS, history_panel, risk_color
from core.rules import format_amount

if TYPE_CHECKING:
    from core.trail import TrailRow


def _layers(rows: Sequence[TrailRow]):
    """Одинаковый счёт в разных шагах круга показываем в каждом его слое."""
    layers = defaultdict(list)
    for i, row in enumerate(rows):
        layers[row.step].append(i)
    accounts = {}
    for step in sorted(layers, key=abs):
        # Сохраняем порядок веток, даже если их продолжения пришли в другом порядке.
        if step > 0:
            layers[step].sort(key=lambda i: accounts[step].index(rows[i].sender))
        if step < 0:
            layers[step].sort(key=lambda i: accounts[step + 1].index(rows[i].receiver))
        if step <= 0:
            accounts[step] = list(dict.fromkeys(rows[i].sender for i in layers[step]))
        if step >= 0:
            accounts[step + 1] = list(dict.fromkeys(rows[i].receiver for i in layers[step]))
    return layers, accounts


def _pause(minutes: float) -> str:
    seconds = round(minutes * 60)
    if seconds < 60:
        return f"{seconds} с"
    if seconds < 3600:
        n, rem = divmod(seconds, 60)
        return f"{n} мин {rem} с" if rem else f"{n} мин"
    n, rem = divmod(seconds // 60, 60)
    return f"{n} ч {rem} мин" if rem else f"{n} ч"


def _svg(rows: Sequence[TrailRow], count: int, vertical: bool, ids: dict[str, int],
         account_scores: dict[str, int], selected: str | None) -> str:
    layers, accounts = _layers(rows)
    orientation = "mobile" if vertical else "desktop"
    # Продольная ось идёт по времени, поперечная разделяет ветви.
    pitch = 124 if vertical else (214 if len(layers) >= 4 else 266)
    lane = 98 if vertical else 106
    cross = lane * max(map(len, layers.values()))
    offset = 24 if vertical else 54
    length = offset * 2 + pitch * len(layers)

    def xy(t, side):
        return (side, t) if vertical else (t, side)

    def point(t, side):
        x, y = xy(t, side)
        return f"{x},{y}"

    def position(level, index, total):
        return offset + (level - min(layers)) * pitch, round((index + 0.5) * cross / total)

    width, height = xy(length, cross)
    svg = [
        f'<svg class="{orientation}" viewBox="0 0 {width} {height}" '
        f'style="min-width:{round(width * .92)}px;max-width:{width}px" '
        'role="group" aria-label="Переводы по времени и сумме">',
    ]
    for color in RISK_COLORS:
        outline = ' stroke="#FFFCF6" stroke-width="1.5" stroke-linejoin="round"' if color == RISK_COLORS[3] else ""
        svg.append(f'<defs><marker id="arrow-{orientation}-{color[1:]}" overflow="visible" markerWidth="8" markerHeight="8" '
                   'refX="7" refY="4" orient="auto" markerUnits="userSpaceOnUse">'
                   f'<path fill="{color}"{outline} d="M0,0 L8,4 L0,8 Z"/></marker></defs>')
    nodes = {(level, account): position(level, i, len(group))
             for level, group in accounts.items() for i, account in enumerate(group)}
    shown = {}
    for step, indices in layers.items():
        for slot, i in enumerate(indices):
            if i >= count:
                continue
            row = rows[i]
            source = (step, row.sender)
            target = (step + 1, row.receiver)
            shown[source] = nodes[source]
            shown[target] = nodes[target]
            start, a = nodes[source]
            end, b = nodes[target]
            mid, side = position(step + .5, slot, len(indices))
            x, y = xy(mid, side)
            node_r, card_r = (15, 30) if vertical else (42, 46)
            # Обе кривые заканчиваются вдоль оси времени: стрелки смотрят на получателя.
            p, q = start + node_r, mid - card_r
            r, s = mid + card_r, end - node_r - 2
            u, v = (p + q) // 2, (r + s) // 2
            path = (f"M{point(p, a)} C{point(u, a)} {point(u, side)} {point(q, side)} "
                    f"M{point(r, side)} C{point(v, side)} {point(v, b)} {point(s, b)}")
            amount = format_amount(row.amount) + " ₸"
            pause = _pause(row.pause_minutes) if step else ""
            detail = escape(f"{row.transaction_id} · {row.sender} → {row.receiver} · "
                            f"{row.timestamp:%d.%m.%Y %H:%M:%S} · {amount} · скор {row.risk_score}"
                            + (f" · пауза {pause}" if step else " · Старт"))
            kind = "start" if not step else "transfer"
            active = " current" if i == count - 1 else ""
            fit = ' textLength="80" lengthAdjust="spacingAndGlyphs"' if len(amount) > 11 else ""
            color = risk_color(row.risk_score)
            outline = f'<path class="outline" d="{path}"/>' if color == RISK_COLORS[3] else ""
            svg.append(
                f'<g class="{kind}{active}" tabindex="0" aria-label="{detail}" '
                f'data-source="{ids[row.sender]}" data-target="{ids[row.receiver]}">'
                f'<title>{detail}</title>{outline}'
                f'<path class="line" d="{path}" stroke="{color}" '
                f'marker-end="url(#arrow-{orientation}-{color[1:]})"/>'
                f'<g transform="translate({x} {y})">'
                '<rect x="-46" y="-30" width="92" height="60" rx="10"/>'
                f'<text y="-11" class="amount"{fit}>{escape(amount)}</text>'
                f'<text y="5">{row.timestamp:%H:%M:%S}</text>'
                f'<text y="21" class="pause">{("+" + pause) if step else "СТАРТ"}</text>'
                '</g></g>'
            )
    for (_, account), pos in shown.items():
        x, y = xy(*pos)
        label = account if len(account) <= 8 else account[:4] + "…" + account[-3:]
        score = account_scores.get(account, 0)
        color = risk_color(score)
        ink = "#FFFCF6" if color in (RISK_COLORS[0], RISK_COLORS[3]) else "#14120e"
        active = "true" if selected == account else "false"
        tooltip = escape(f"Счёт {account} · скор {score}")
        svg.append(
            f'<g class="account" data-account="{ids[account]}" data-band="{RISK_COLORS.index(color)}" role="button" tabindex="0" '
            f'aria-pressed="{active}" aria-label="{tooltip}" transform="translate({x} {y})">'
            f'<title>{tooltip}</title>'
            f'<rect x="-42" y="-15" width="84" height="30" rx="15" style="fill:{color}"/>'
            f'<text y="4" style="fill:{ink}">{escape(label)}</text></g>'
        )
    return "".join(svg) + "</svg>"


def render_trail_graph(rows: Sequence[TrailRow], visible_count: int, theme: str = "auto", *,
                       account_scores: dict[str, int] | None = None,
                       histories: dict[str, list[str]] | None = None,
                       account: str | None = None) -> str:
    """Готовый HTML для Streamlit. Поля из CSV попадают только в экранированный текст."""
    if not rows:
        return '<p lang="ru">Нет переводов для отображения.</p>'
    count = min(len(rows), max(1, visible_count))
    mode = theme if theme in ("light", "dark") else "auto"
    ids = {name: i for i, name in enumerate(dict.fromkeys(
        n for row in rows[:count] for n in (row.sender, row.receiver)))}
    if histories is None:
        histories = defaultdict(list)
        for row in sorted(rows[:count], key=lambda r: (r.timestamp, r.transaction_id)):
            text = (f"{row.timestamp:%d.%m.%Y %H:%M:%S} · {row.transaction_id} · "
                    f"{row.sender} → {row.receiver} · {format_amount(row.amount)} ₸ · скор {row.risk_score}")
            for name in (row.sender, row.receiver):
                histories[name].append(text)
    if account_scores is None:
        account_scores = {name: 0 for name in ids}
        for row in rows[:count]:
            for name in (row.sender, row.receiver):
                account_scores[name] = max(account_scores[name], row.risk_score)
    return (f'<!doctype html><html lang="ru" class="{mode}"><head><meta charset="utf-8">'
            + _STYLE + f'<style>{HISTORY_STYLE}</style></head><body><main>'
            + _svg(rows, count, False, ids, account_scores, account)
            + _svg(rows, count, True, ids, account_scores, account)
            + f'</main><footer><b>{count} / {len(rows)}</b>'
            + '<span aria-live="polite"></span></footer>'
            + history_panel(ids, account_scores, histories) + _SCRIPT + '</body></html>')


_STYLE = """
<style>
:root {color-scheme:dark;--bg:#030305;--ink:#FFFCF6;--muted:#B8B3AA;--card:#1E2024;
  --border:#32353D;--accent:#FFFCF6;--pulse:#FFFCF6}
body {margin:0;display:flex;flex-direction:column;height:100vh;background:var(--bg);
  color:var(--ink);font:12px/1.4 "Noto Sans","Segoe UI",sans-serif;font-variant-numeric:tabular-nums}
main {flex:1;min-height:0;display:flex;overflow:auto}
svg {font-family:ui-monospace,"Noto Sans Mono",monospace;flex:none;display:block;margin:auto;width:100%;height:auto;text-anchor:middle}
.mobile {display:none}
@media (max-width:650px) {.desktop {display:none}.mobile {display:block}}
.line {fill:none;stroke-width:2.3}
.outline {stroke:#FFFCF6;fill:none;stroke-width:5.3}
.linked .outline {stroke-width:7}
.muted {opacity:.3}
.linked .line {stroke-width:4}
rect {fill:var(--bg);stroke:var(--border);stroke-width:1.2}
text {fill:var(--muted)}
.amount {font-size:13px;font-weight:700;fill:var(--ink)}
.pause {fill:var(--accent);font-weight:600}
.start rect {stroke:#FFFCF6}
.start text {fill:#FFFCF6}
.start .pause {letter-spacing:1px;font-size:11px}
.account rect {stroke:none}
.account[data-band="2"] rect,.account[data-band="3"] rect {stroke:#FFFCF6;stroke-width:1.7}
.account text {font-weight:600}
.account[aria-pressed=true] rect {stroke:var(--ink);stroke-width:4}
g[tabindex] {cursor:pointer;outline:none}
.transfer.current rect,g[data-source]:focus rect,g[data-source]:hover rect {stroke:var(--pulse);stroke-width:2}
@media (prefers-reduced-motion:no-preference) {
  .current {animation:appear .3s ease-out}
  @keyframes appear {from {opacity:.1} to {opacity:1}}
}
footer {display:flex;align-items:center;gap:10px;padding:7px 10px;background:var(--card);
  border-top:1px solid var(--border);color:var(--muted)}
footer b {color:var(--accent);white-space:nowrap}
footer span {overflow-wrap:anywhere;max-height:3.1em;overflow:auto}
body:has(#history:not([hidden])) footer {display:none}
</style>
"""


_SCRIPT = "<script>" + HISTORY_SCRIPT + """
const root = document.documentElement;
if (root.classList.contains('auto')) {
  root.classList.toggle('dark', matchMedia('(prefers-color-scheme:dark)').matches);
}
const pane = document.querySelector('main');
const info = document.querySelector('footer span');
const nodes = pane.querySelectorAll('.account');
const links = pane.querySelectorAll('[data-source]');
const original = pane.querySelector('[aria-pressed=true]')?.dataset.account;
function highlight(index) {
  for (const node of nodes) {
    node.setAttribute('aria-pressed', String(node.dataset.account === index));
  }
  for (const item of links) {
    const incident = item.dataset.source === index || item.dataset.target === index;
    item.classList.toggle('linked', !panel.hidden && incident);
    item.classList.toggle('muted', !panel.hidden && !incident);
  }
}
function resetSelection() {
  panel.hidden = true;
  highlight(original);
}
for (const node of nodes) {
  const select = () => {
    showHistory(node.dataset.account);
    highlight(node.dataset.account);
    node.scrollIntoView({block:'nearest', inline:'nearest'});
  };
  node.addEventListener('click', select);
  node.addEventListener('keydown', event => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      select();
    }
  });
}
for (const item of links) {
  const describe = () => info.textContent = item.getAttribute('aria-label');
  item.addEventListener('click', resetSelection);
  for (const event of ['focus', 'click', 'mouseenter']) item.addEventListener(event, describe);
}
function locate() {
  if (!panel.hidden || !pane.clientWidth || !pane.clientHeight) return;
  const active = [...pane.querySelectorAll('.current')].find(el => el.getClientRects().length);
  if (!active) return;
  info.textContent = active.getAttribute('aria-label');
  const box = active.querySelector('rect').getBoundingClientRect();
  pane.scrollLeft += box.left + box.width/2 - pane.clientWidth/2;
  pane.scrollTop += box.top + box.height/2 - pane.clientHeight/2;
}
new ResizeObserver(locate).observe(pane);
</script>
"""
