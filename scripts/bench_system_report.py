"""Turn the benchmark records into docs/benchmark/BENCHMARK.md and docs/benchmark/benchmark.html (charts).

Every number comes from data/<round>/results.json; nothing is judged by a model.

    .venv/Scripts/python scripts/bench_system_report.py
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "benchmark"
TIERS = ("easy", "medium", "hard")
BUDGET = 7.0
ROUNDS = [
    ("bench_system", "Round 1",
     "Before the toolchain fix. Two parallel `npm install`s shared one npm cache and silently skipped Rollup's "
     "Windows native package, so `vite build` could not start in 13 of 15 apps; a cached install stamp kept the "
     "broken `node_modules` through all 4 retries. This measures the environment bug, not the agents."),
    ("bench_system_r2", "Round 2",
     "After the fix (installs serialised, Rollup's native binding probed, broken installs rebuilt). All 15 apps "
     "ran; the suite was paused once for a user build, and smart-notes was cancelled at that pause."),
]


def outcome(r: dict) -> str:
    err = str(r.get("error") or "")
    if r["verified"]:
        return "Verified"
    if r["status"] == "cancelled":
        return "Cancelled at pause"
    if any(k in err for k in ("contract operations no", "OpenAPI", "is not in the contract", "the plan has no")):
        return "Planner: plan rejected"
    if "requested a contract change" in err:
        return "Builder asked for a contract change"
    if "frontend: build (vite)" in r["failed_checks"] and not r["reverify"]:
        return "Toolchain: npm install race" if r["round"] == "Round 1" else "Reviewer rejected"
    return "Reviewer rejected"


def pct(n: int, d: int) -> str:
    return f"{100 * n / d:.0f}%" if d else "n/a"


def load() -> list[dict]:
    rows = []
    for folder, name, _ in ROUNDS:
        for r in json.loads((ROOT / "data" / folder / "results.json").read_text(encoding="utf-8")):
            r["round"] = name
            r["outcome"] = outcome(r)
            r["minutes"] = round((r["wall_s"] or 0) / 60, 1)
            r["loc"] = r["backend_loc"] + r["frontend_loc"]
            rows.append(r)
    return rows


def summary(rs: list[dict]) -> dict:
    ver = [r for r in rs if r["verified"]]
    done = [r for r in rs if r["status"] != "cancelled"]
    cost = sum(r["cost_usd"] for r in rs)
    return {
        "apps": len(rs), "finished": len(done), "verified": len(ver),
        "reverified": sum(1 for r in ver if r["reverify"] and all(r["reverify"].values())),
        "first_pass": sum(r["first_pass"] for r in rs), "cost": cost,
        "cost_per_verified": cost / len(ver) if ver else None,
        "median_min_verified": statistics.median([r["minutes"] for r in ver]) if ver else None,
        "loc_verified": sum(r["loc"] for r in ver),
        "endpoints_verified": sum(r["endpoints"] for r in ver),
        "checks_passed": sum(r["required_checks"]["passed"] for r in ver),
        "checks_total": sum(r["required_checks"]["total"] for r in ver),
    }


def markdown(rows: list[dict]) -> str:
    total = sum(r["cost_usd"] for r in rows)
    lines = ["# AgentForge system benchmark", "",
             "Real applications built end to end through the AgentForge API: the Planner writes the plan and OpenAPI "
             "contract, the Backend and Frontend agents build against it, the deterministic Reviewer and browser visual "
             "QA verify, all on the production model profile (Nemotron 3 Super + Beam). An app counts as **verified** "
             "only when every required check passes; each verified app was then re-checked independently (pytest, "
             "the contract test and `npm run build` re-run from scratch).", "",
             f"**Spend: ${total:.2f} of the ${BUDGET:.0f} budget** (router cost estimates; the guard never starts a run "
             "unless its full $0.75 cap still fits).", "",
             "Charts: open `benchmark.html` in any browser.", ""]
    for _folder, name, note in ROUNDS:
        rs = [r for r in rows if r["round"] == name]
        s = summary(rs)
        lines += [f"## {name}", "", note, "",
                  "| Metric | Result |", "|---|---|",
                  f"| Apps verified | **{s['verified']}/{s['apps']}** ({pct(s['verified'], s['apps'])}); "
                  f"{s['verified']}/{s['finished']} of apps that ran to the end |",
                  f"| Independently re-verified | {s['reverified']}/{s['verified']} |",
                  f"| Approved on the first review | {s['first_pass']}/{s['apps']} |",
                  f"| Cost | ${s['cost']:.2f}" + (f" (${s['cost_per_verified']:.3f} per verified app)" if s["cost_per_verified"] else "") + " |",
                  "| Median build time, verified apps | " + (f"{s['median_min_verified']:.1f} min" if s["median_min_verified"] else "n/a") + " |",
                  f"| Verified apps contain | {s['endpoints_verified']} API endpoints, {s['loc_verified']:,} lines of code, "
                  f"{s['checks_passed']}/{s['checks_total']} required checks passed |", "",
                  "| Tier | Verified | Avg cost | Avg time |", "|---|---|---|---|"]
        for t in TIERS:
            g = [r for r in rs if r["tier"] == t]
            if g:
                lines.append(f"| {t} | {sum(r['verified'] for r in g)}/{len(g)} | "
                             f"${statistics.mean(r['cost_usd'] for r in g):.3f} | {statistics.mean(r['minutes'] for r in g):.1f} min |")
        lines += ["", "| App | Tier | Outcome | Re-verified | Checks | Endpoints | Lines | Cost | Time |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for r in rs:
            rv = r["reverify"]
            lines.append(f"| {r['app']} | {r['tier']} | {r['outcome']} | "
                         f"{('yes' if all(rv.values()) else 'no') if rv else '-'} | "
                         f"{r['required_checks']['passed']}/{r['required_checks']['total']} | {r['endpoints']} | "
                         f"{r['loc']:,} | ${r['cost_usd']:.3f} | {r['minutes']} min |")
        lines.append("")
    lines += ["## What the failures were", "",
              "- **Toolchain: npm install race** (round 1, 13 apps): fixed in `engine/agents/frontend_checks.py`.",
              "- **Planner: plan rejected** (round 2: kanban, ecommerce, learning): the deterministic validator stopped "
              "the run before any code was written, for $0.02 each. kanban's tasks described endpoints in prose but "
              "listed none; the same gap failed a user build and was fixed during this round "
              "(`assign_uncovered_endpoints` in `engine/planner/validate.py`). ecommerce's contract was not a usable "
              "OpenAPI document; learning's tasks named an endpoint missing from its own contract and it had no "
              "frontend task.",
              "- **Builder asked for a contract change** (event-booking in both rounds, learning in round 1): the builder "
              "found a real contract inconsistency and stopped rather than guess.",
              "- **Reviewer rejected** (saas-dashboard, round 2): the backend failed the contract test after 4 attempts.", "",
              "Raw records with run ids, per-model usage and tokens: `results_round1.json`, `results_round2.json`. "
              "Reproduce with `scripts/bench_system.py --budget <usd> --out <folder>`.", ""]
    return "\n".join(lines)


HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AgentForge Benchmark</title>
<style>
:root {
  color-scheme: light;
  --page: #f6f6f4; --surface: #fcfcfb; --border: rgba(11,11,11,0.10);
  --text: #0b0b0b; --text-2: #52514e; --muted: #7a7974;
  --grid: #e1e0d9; --axis: #c3c2b7;
  --s1: #2a78d6; --s2: #eb6834;
  --good: #0ca30c; --critical: #d03b3b; --warning: #fab219; --neutral: #a8a79f;
  --good-text: #006300;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --page: #111110; --surface: #1a1a19; --border: rgba(255,255,255,0.10);
    --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86;
    --grid: #2c2c2a; --axis: #383835;
    --s1: #3987e5; --s2: #d95926; --neutral: #6b6a64; --good-text: #0ca30c;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --page: #111110; --surface: #1a1a19; --border: rgba(255,255,255,0.10);
  --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86;
  --grid: #2c2c2a; --axis: #383835;
  --s1: #3987e5; --s2: #d95926; --neutral: #6b6a64; --good-text: #0ca30c;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--page); color: var(--text);
  font: 14px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 1120px; margin: 0 auto; padding: 32px 16px 64px; }
h1 { font-size: 26px; margin: 0 0 6px; letter-spacing: -0.01em; }
h2 { font-size: 16px; margin: 0 0 2px; }
.lede { color: var(--text-2); max-width: 760px; margin: 0 0 24px; }
.sub { color: var(--muted); font-size: 13px; margin: 0 0 14px; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 16px; }
.tile, .card { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; }
.tile { padding: 14px 16px; }
.tile .k { color: var(--text-2); font-size: 12px; }
.tile .v { font-size: 28px; font-weight: 650; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; }
.tile .d { color: var(--muted); font-size: 12px; }
.grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(440px, 1fr)); gap: 16px; margin-bottom: 16px; }
@media (max-width: 520px) { .grid2 { grid-template-columns: 1fr; } }
.card { padding: 18px 18px 14px; overflow: hidden; }
.legend { display: flex; flex-wrap: wrap; gap: 14px; font-size: 12px; color: var(--text-2); margin: 0 0 8px; }
.legend i { display: inline-block; width: 10px; height: 10px; border-radius: 3px; margin-right: 6px; vertical-align: -1px; }
svg { display: block; width: 100%; height: auto; overflow: visible; }
svg text { fill: var(--text-2); font-size: 11px; font-variant-numeric: tabular-nums; }
svg .val { fill: var(--text); font-weight: 600; }
.mark { transition: opacity .12s; }
.mark:hover { opacity: .8; }
#tip { position: fixed; pointer-events: none; background: var(--surface); color: var(--text);
  border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; font-size: 12px;
  box-shadow: 0 6px 20px rgba(0,0,0,.15); opacity: 0; transition: opacity .1s; max-width: 280px; z-index: 9; }
#tip b { display: block; margin-bottom: 2px; }
.meter { height: 14px; border-radius: 7px; background: var(--grid); overflow: hidden; display: flex; gap: 2px; margin: 10px 0 8px; }
.meter span { display: block; height: 100%; }
table { width: 100%; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 7px 8px; border-bottom: 1px solid var(--grid); white-space: nowrap; }
th { color: var(--muted); font-weight: 500; font-size: 12px; }
td.num, th.num { text-align: right; }
.tablewrap { overflow-x: auto; }
.pill { display: inline-flex; align-items: center; gap: 5px; }
.pill::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: var(--c); }
.ok { color: var(--good-text); font-weight: 600; }
.foot { color: var(--muted); font-size: 12px; margin-top: 20px; }
</style>
</head>
<body>
<main>
  <h1>AgentForge system benchmark</h1>
  <p class="lede">Real apps built end to end through the AgentForge API: Planner, Backend and Frontend agents, the deterministic
    Reviewer and browser visual QA, on the production models (Nemotron 3 Super + Beam). An app is <b>verified</b> only when every
    required check passes, and each verified app was re-checked independently (pytest, contract test and frontend build re-run).</p>

  <div class="tiles" id="tiles"></div>

  <div class="card" style="margin-bottom:16px">
    <h2>Budget used</h2>
    <p class="sub" id="budgetSub"></p>
    <div class="meter" id="meter"></div>
    <div class="legend" id="meterLegend"></div>
  </div>

  <div class="grid2">
    <div class="card">
      <h2>Verified rate by difficulty</h2>
      <p class="sub">Share of apps that passed every required check</p>
      <div class="legend"><span><i style="background:var(--s1)"></i>Round 1 (before toolchain fix)</span><span><i style="background:var(--s2)"></i>Round 2 (after fix)</span></div>
      <svg id="tierChart"></svg>
    </div>
    <div class="card">
      <h2>Outcome of every build</h2>
      <p class="sub">Count of apps by how the build ended</p>
      <div class="legend"><span><i style="background:var(--s1)"></i>Round 1</span><span><i style="background:var(--s2)"></i>Round 2</span></div>
      <svg id="outcomeChart"></svg>
    </div>
  </div>

  <div class="grid2">
    <div class="card">
      <h2>Cost per app, round 2</h2>
      <p class="sub">USD, router estimate. Hard cap per run: $0.75</p>
      <div class="legend"><span><i style="background:var(--good)"></i>Verified</span><span><i style="background:var(--neutral)"></i>Not verified</span></div>
      <svg id="costChart"></svg>
    </div>
    <div class="card">
      <h2>Build time per app, round 2</h2>
      <p class="sub">Minutes from request to final verdict</p>
      <div class="legend"><span><i style="background:var(--good)"></i>Verified</span><span><i style="background:var(--neutral)"></i>Not verified</span></div>
      <svg id="timeChart"></svg>
    </div>
  </div>

  <div class="card">
    <h2>Every app</h2>
    <p class="sub">Table view of all runs (both rounds)</p>
    <div class="tablewrap"><table id="table"></table></div>
  </div>

  <p class="foot">Every number comes from the run records in <code>results_round1.json</code> and <code>results_round2.json</code>; nothing is scored by a model.</p>
</main>
<div id="tip"></div>
<script>
const DATA = __DATA__;
const $ = id => document.getElementById(id);
const NS = "http://www.w3.org/2000/svg";
const el = (tag, attrs, parent, text) => { const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]); if (text != null) e.textContent = text; parent && parent.appendChild(e); return e; };
const tip = $("tip");
function hover(node, html) {
  node.addEventListener("mousemove", ev => { tip.innerHTML = html; tip.style.opacity = 1;
    const x = Math.min(ev.clientX + 14, innerWidth - tip.offsetWidth - 8); tip.style.left = x + "px"; tip.style.top = (ev.clientY + 14) + "px"; });
  node.addEventListener("mouseleave", () => tip.style.opacity = 0);
}
// Bar with only the data end rounded (4px), anchored square to the baseline.
function hbar(g, x, y, w, h, fill) {
  const r = Math.min(4, w, h / 2);
  if (w <= 0) return el("rect", {x, y, width: 0, height: h}, g);
  return el("path", {class: "mark", fill, d: `M${x},${y}h${w - r}a${r},${r} 0 0 1 ${r},${r}v${h - 2 * r}a${r},${r} 0 0 1 -${r},${r}h-${w - r}z`}, g);
}
function vbar(g, x, base, w, h, fill) {
  const r = Math.min(4, h, w / 2);
  if (h <= 0) return el("rect", {x, y: base, width: w, height: 0}, g);
  return el("path", {class: "mark", fill, d: `M${x},${base}v-${h - r}a${r},${r} 0 0 1 ${r},-${r}h${w - 2 * r}a${r},${r} 0 0 1 ${r},${r}v${h - r}z`}, g);
}
const money = v => "$" + v.toFixed(v < 1 ? 3 : 2);

// Tiles
const r1 = DATA.summary["Round 1"], r2 = DATA.summary["Round 2"];
const tiles = [
  ["Verified, round 2", `${r2.verified}/${r2.apps}`, `${Math.round(100 * r2.verified / r2.finished)}% of the ${r2.finished} builds that ran to the end`],
  ["Independently re-verified", `${r2.reverified}/${r2.verified}`, "pytest, contract test, build re-run"],
  ["Cost per verified app", money(r2.cost_per_verified), `round 2 total ${money(r2.cost)}`],
  ["Median build time", `${r2.median_min_verified.toFixed(1)} min`, "verified apps, round 2"],
  ["Required checks passed", `${r2.checks_passed}/${r2.checks_total}`, `${r2.endpoints_verified} endpoints, ${r2.loc_verified.toLocaleString()} lines`],
];
$("tiles").innerHTML = tiles.map(([k, v, d]) => `<div class="tile"><div class="k">${k}</div><div class="v">${v}</div><div class="d">${d}</div></div>`).join("");

// Budget meter
const spent1 = r1.cost, spent2 = r2.cost, left = DATA.budget - spent1 - spent2;
$("budgetSub").textContent = `${money(spent1 + spent2)} of $${DATA.budget} spent, ${money(left)} unspent`;
[[spent1, "var(--s1)", "Round 1"], [spent2, "var(--s2)", "Round 2"]].forEach(([v, c, n]) => {
  const s = document.createElement("span"); s.style.width = (100 * v / DATA.budget) + "%"; s.style.background = c; $("meter").appendChild(s);
  s.addEventListener("mousemove", ev => { tip.innerHTML = `<b>${n}</b>${money(v)}`; tip.style.opacity = 1; tip.style.left = (ev.clientX + 14) + "px"; tip.style.top = (ev.clientY + 14) + "px"; });
  s.addEventListener("mouseleave", () => tip.style.opacity = 0);
});
$("meterLegend").innerHTML = `<span><i style="background:var(--s1)"></i>Round 1 ${money(spent1)}</span><span><i style="background:var(--s2)"></i>Round 2 ${money(spent2)}</span><span><i style="background:var(--grid)"></i>Unspent ${money(left)}</span>`;

// Verified rate by tier (grouped vertical bars, one % axis)
(function () {
  const W = 460, H = 240, L = 36, B = 28, T = 16, svg = $("tierChart");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const ph = H - B - T, y = v => T + ph * (1 - v / 100);
  [0, 25, 50, 75, 100].forEach(v => { el("line", {x1: L, x2: W, y1: y(v), y2: y(v), stroke: v ? "var(--grid)" : "var(--axis)"}, svg);
    el("text", {x: L - 6, y: y(v) + 4, "text-anchor": "end"}, svg, v + "%"); });
  const tiers = ["easy", "medium", "hard"], gw = (W - L) / 3, bw = 34;
  tiers.forEach((t, i) => {
    const cx = L + gw * i + gw / 2;
    el("text", {x: cx, y: H - 8, "text-anchor": "middle"}, svg, t);
    ["Round 1", "Round 2"].forEach((rn, j) => {
      const d = DATA.tiers[rn][t]; const v = d.apps ? 100 * d.verified / d.apps : 0;
      const x = cx + (j ? 1 : -bw - 2);
      const b = vbar(svg, x, y(0), bw, ph * v / 100, j ? "var(--s2)" : "var(--s1)");
      el("text", {class: "val", x: x + bw / 2, y: y(v) - 5, "text-anchor": "middle"}, svg, `${d.verified}/${d.apps}`);
      const hit = el("rect", {x, y: T, width: bw, height: ph, fill: "transparent"}, svg);
      hover(hit, `<b>${rn}, ${t}</b>${d.verified} of ${d.apps} verified (${Math.round(v)}%)`);
    });
  });
})();

// Outcomes (horizontal grouped bars)
(function () {
  const cats = DATA.outcomes, W = 460, L = 210, rowH = 34, bh = 12, T = 4;
  const H = T + cats.length * rowH + 4, svg = $("outcomeChart"); svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const max = Math.max(...cats.flatMap(c => [c["Round 1"], c["Round 2"]])), sx = v => (W - L - 30) * v / max;
  el("line", {x1: L, x2: L, y1: T, y2: H - 4, stroke: "var(--axis)"}, svg);
  cats.forEach((c, i) => {
    const y0 = T + i * rowH + 4;
    el("text", {x: L - 8, y: y0 + bh + 3, "text-anchor": "end"}, svg, c.name);
    ["Round 1", "Round 2"].forEach((rn, j) => {
      const yy = y0 + j * (bh + 2), v = c[rn];
      hbar(svg, L, yy, sx(v), bh, j ? "var(--s2)" : "var(--s1)");
      el("text", {class: "val", x: L + sx(v) + 5, y: yy + bh - 2}, svg, v);
      hover(el("rect", {x: L, y: yy, width: W - L, height: bh, fill: "transparent"}, svg), `<b>${c.name}</b>${rn}: ${v} app${v === 1 ? "" : "s"}`);
    });
  });
})();

// Per-app bars for round 2
function perApp(id, key, fmt, cap) {
  const rows = DATA.rows.filter(r => r.round === "Round 2");
  const W = 460, L = 104, rowH = 22, bh = 14, T = 4, H = T + rows.length * rowH + 6, svg = $(id);
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const max = Math.max(cap || 0, ...rows.map(r => r[key])), sx = v => (W - L - 52) * v / max;
  if (cap) { el("line", {x1: L + sx(cap), x2: L + sx(cap), y1: T, y2: H - 6, stroke: "var(--axis)", "stroke-dasharray": "3 3"}, svg);
    el("text", {x: L + sx(cap) - 4, y: H - 8, "text-anchor": "end"}, svg, "cap " + fmt(cap)); }
  el("line", {x1: L, x2: L, y1: T, y2: H - 6, stroke: "var(--axis)"}, svg);
  rows.forEach((r, i) => {
    const y = T + i * rowH + 3;
    el("text", {x: L - 8, y: y + bh - 3, "text-anchor": "end"}, svg, r.app);
    hbar(svg, L, y, Math.max(sx(r[key]), 1), bh, r.verified ? "var(--good)" : "var(--neutral)");
    el("text", {class: "val", x: L + sx(r[key]) + 5, y: y + bh - 3}, svg, fmt(r[key]));
    hover(el("rect", {x: 0, y: y - 3, width: W, height: rowH, fill: "transparent"}, svg),
      `<b>${r.app} (${r.tier})</b>${r.outcome}<br>${money(r.cost_usd)} · ${r.minutes} min · ${r.endpoints} endpoints · ${r.loc.toLocaleString()} lines`);
  });
}
perApp("costChart", "cost_usd", money, 0.75);
perApp("timeChart", "minutes", v => v.toFixed(1) + " min");

// Table
const colour = o => o === "Verified" ? "var(--good)" : o === "Cancelled at pause" ? "var(--neutral)" : "var(--critical)";
$("table").innerHTML = `<thead><tr><th>Round</th><th>App</th><th>Tier</th><th>Outcome</th><th>Re-verified</th><th class="num">Checks</th><th class="num">Endpoints</th><th class="num">Lines</th><th class="num">Cost</th><th class="num">Time</th></tr></thead><tbody>` +
  DATA.rows.map(r => `<tr><td>${r.round}</td><td>${r.app}</td><td>${r.tier}</td><td><span class="pill" style="--c:${colour(r.outcome)}">${r.outcome}</span></td>` +
    `<td>${r.reverify_ok === null ? "–" : r.reverify_ok ? '<span class="ok">✓ yes</span>' : "no"}</td>` +
    `<td class="num">${r.checks}</td><td class="num">${r.endpoints}</td><td class="num">${r.loc.toLocaleString()}</td><td class="num">${money(r.cost_usd)}</td><td class="num">${r.minutes} min</td></tr>`).join("") + "</tbody>";
</script>
</body>
</html>
"""


def html(rows: list[dict]) -> str:
    names = [n for _, n, _ in ROUNDS]
    order = ["Verified", "Toolchain: npm install race", "Planner: plan rejected",
             "Builder asked for a contract change", "Reviewer rejected", "Cancelled at pause"]
    data = {
        "budget": BUDGET,
        "summary": {n: summary([r for r in rows if r["round"] == n]) for n in names},
        "tiers": {n: {t: {"apps": sum(1 for r in rows if r["round"] == n and r["tier"] == t),
                          "verified": sum(1 for r in rows if r["round"] == n and r["tier"] == t and r["verified"])}
                      for t in TIERS} for n in names},
        "outcomes": [{"name": o, **{n: sum(1 for r in rows if r["round"] == n and r["outcome"] == o) for n in names}}
                     for o in order if any(r["outcome"] == o for r in rows)],
        "rows": [{"round": r["round"], "app": r["app"], "tier": r["tier"], "outcome": r["outcome"],
                  "verified": r["verified"], "cost_usd": r["cost_usd"], "minutes": r["minutes"],
                  "endpoints": r["endpoints"], "loc": r["loc"],
                  "checks": f"{r['required_checks']['passed']}/{r['required_checks']['total']}",
                  "reverify_ok": all(r["reverify"].values()) if r["reverify"] else None} for r in rows],
    }
    return HTML.replace("__DATA__", json.dumps(data))


def main() -> None:
    rows = load()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "BENCHMARK.md").write_text(markdown(rows), encoding="utf-8")
    (OUT / "benchmark.html").write_text(html(rows), encoding="utf-8")
    for i, (folder, _, _) in enumerate(ROUNDS, 1):
        (OUT / f"results_round{i}.json").write_text(
            (ROOT / "data" / folder / "results.json").read_text(encoding="utf-8"), encoding="utf-8")
    print(OUT)


if __name__ == "__main__":
    main()
