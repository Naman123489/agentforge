"""Compare AgentForge (round 2) with single-shot builds by other models on the same 15 apps.

Writes docs/benchmark/COMPARISON.md, docs/benchmark/comparison.html (charts) and results_oneshot.json.
Every number comes from data/bench_system_r2/results.json and data/bench_oneshot/results.json.

    .venv/Scripts/python scripts/bench_compare_report.py
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path

from bench_system_report import OUT, ROOT, TIERS, outcome

AGENTFORGE = "AgentForge"
ORDER = ["openai/gpt-oss-120b", "google/gemma-3-27b-it", "nvidia/nemotron-3-super-120b-a12b",
         "deepseek-ai/DeepSeek-V4-Pro", "Qwen/Qwen3.5-397B-A17B", "moonshotai/Kimi-K2.7-Code"]


def fail_reason(r: dict) -> str:
    """The first check a single-shot build failed, grouped into a few plain buckets."""
    if r["verified"]:
        return "Verified"
    if not r["files"]:
        return "No files (output budget spent)" if r["finish_reason"] == "length" else "No files"
    first = r["failed"][0]
    if first in ("contract valid", "required files", "compiles", "lint (ruff)", "pytest", "contract test"):
        return ("Backend: its own tests fail" if first == "pytest" else
                "Backend: breaks its own contract" if first == "contract test" else "Backend: invalid contract or code")
    if first == "no placeholders":
        return "Frontend: alert() / placeholders"
    if first in ("typecheck (tsc)", "build (vite)"):
        return "Frontend: does not compile"
    return "Frontend: " + first


def load() -> dict:
    af = json.loads((ROOT / "data" / "bench_system_r2" / "results.json").read_text(encoding="utf-8"))
    for r in af:
        r["round"] = "Round 2"
        r["outcome"] = outcome(r)
    shots = json.loads((ROOT / "data" / "bench_oneshot" / "results.json").read_text(encoding="utf-8"))
    apps = sorted(((r["app"], r["tier"]) for r in af), key=lambda a: TIERS.index(a[1]))
    systems = [{"name": AGENTFORGE, "maker": "NVIDIA Nemotron + Beam, multi-agent", "kind": "agent",
                "runs": {r["app"]: {"verified": r["verified"], "cost": r["cost_usd"], "min": (r["wall_s"] or 0) / 60,
                                    "why": "Verified" if r["verified"] else r["outcome"]} for r in af},
                "checks": None}]
    for m in ORDER:
        rs = [r for r in shots if r["model"] == m]
        if not rs:
            continue
        systems.append({"name": rs[0]["label"], "maker": rs[0]["maker"] + ", single shot", "kind": "shot",
                        "runs": {r["app"]: {"verified": r["verified"], "cost": r["cost_usd"], "min": r["wall_s"] / 60,
                                            "why": fail_reason(r), "failed": r["failed"]} for r in rs},
                        "checks": [sum(c["passed"] for r in rs for c in r["checks"]),
                                   sum(11 for _ in rs)]})  # a build with no files counts as 0 of 11
    for s in systems:
        runs = list(s["runs"].values())
        ver = [x for x in runs if x["verified"]]
        s["verified"] = len(ver)
        s["cost"] = sum(x["cost"] for x in runs)
        s["cost_per_verified"] = s["cost"] / len(ver) if ver else None
        s["median_min"] = statistics.median(x["min"] for x in runs)
        s["tiers"] = {t: sum(1 for a, tt in apps if tt == t and s["runs"].get(a, {}).get("verified")) for t in TIERS}
    return {"apps": apps, "systems": systems,
            "oneshot_cost": sum(r["cost_usd"] for r in shots), "agentforge_cost": systems[0]["cost"]}


def money(x: float | None) -> str:
    return "n/a" if x is None else f"${x:.3f}"


def markdown(d: dict) -> str:
    S = d["systems"]
    af = S[0]
    best = max(S[1:], key=lambda s: s["verified"])
    out = [
        "# AgentForge vs single-shot models",
        "",
        "The same 15 app requests, each built once by six other models in a single reply, then scored by the "
        "same deterministic checks AgentForge's Reviewer uses. No model judges another model.",
        "",
        f"**Result: AgentForge verified {af['verified']}/15 apps. The best single-shot model, {best['name']}, verified "
        f"{best['verified']}/15. Nemotron 3 Super, the model AgentForge's Planner runs on, verified "
        f"{next(s['verified'] for s in S if s['name'] == 'Nemotron 3 Super')}/15 alone.** The gap is the agent loop "
        "(contract-first planning, parallel builders, tests, review and retries), not a stronger model.",
        "",
        "Not every app favours AgentForge: " + "; ".join(
            f"{s['name']} verified {', '.join(a for a, _ in d['apps'] if s['runs'].get(a, {}).get('verified') and not af['runs'][a]['verified'])}"
            for s in S[1:] if any(s['runs'].get(a, {}).get('verified') and not af['runs'][a]['verified'] for a, _ in d['apps']))
        + ", which AgentForge did not. Its losses there were planner rejections and one review failure (see BENCHMARK.md).",
        "",
        "## How the single-shot run works",
        "",
        "- Each model gets the app request plus one system prompt: write `contract/openapi.yaml`, `backend/app.py` "
        "(FastAPI + sqlite), `backend/test_app.py` (pytest), `frontend/src/main.tsx` and `App.tsx` (React + TS), "
        "with the same contract rules and allowed packages the AgentForge Planner and builders get.",
        "- One call, temperature 0.2, streamed, up to 48,000 output tokens (32,000 for Gemma, its limit). No retries, "
        "no feedback.",
        "- The reply is written into the same Vite template AgentForge uses, then scored with 11 checks: contract valid, "
        "required files, compiles, ruff, pytest, contract test (the running API against its own OpenAPI), frontend "
        "files, no placeholders, calls the `/api` backend, `tsc` strict, `vite build`. **Verified = all 11 pass.**",
        "- Sanity check: an app AgentForge verified passes all 11 checks under this scorer.",
        "- All models are served by Nebius Token Factory and priced at its list prices. The real GPT-5 and Gemini APIs "
        "were not reachable with the keys available, so OpenAI and Google are represented by their open-weight models "
        "(gpt-oss-120b, Gemma 3 27B).",
        "",
        "## Summary",
        "",
        "| System | Verified | Easy | Medium | Hard | Checks passed | Total cost | Cost per verified app | Median time |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in S:
        chk = f"{s['checks'][0]}/{s['checks'][1]} ({100 * s['checks'][0] / s['checks'][1]:.0f}%)" if s["checks"] else "-"
        out.append(f"| **{s['name']}** ({s['maker']}) | **{s['verified']}/15** | {s['tiers']['easy']}/5 | "
                   f"{s['tiers']['medium']}/5 | {s['tiers']['hard']}/5 | {chk} | {money(s['cost'])} | "
                   f"{money(s['cost_per_verified'])} | {s['median_min']:.1f} min |")
    out += ["", "AgentForge's checks are a superset (it also runs visual QA and re-verification), so its column shows '-'.",
            "", "## Per app", "", "| App | Tier | " + " | ".join(s["name"] for s in S) + " |",
            "|---|---|" + "---|" * len(S)]
    for a, t in d["apps"]:
        out.append(f"| {a} | {t} | " + " | ".join("**pass**" if s["runs"].get(a, {}).get("verified") else
                                                   ("-" if a not in s["runs"] else "fail") for s in S) + " |")
    out += ["", "## Why single shots fail", "",
            "The first check each failed build broke:", "",
            "| Model | " + " | ".join(REASONS) + " |", "|---|" + "---:|" * len(REASONS)]
    for s in S[1:]:
        whys = [x["why"] for x in s["runs"].values()]
        out.append(f"| {s['name']} | " + " | ".join(str(whys.count(r)) for r in REASONS) + " |")
    out += [
        "",
        "What these look like in the logs:",
        "",
        "- **Invalid contract or code**: an OpenAPI file that does not validate, Python that does not compile or "
        "fails ruff, or a required file missing.",
        "- **Own tests fail** (the most common): a test expects 403 where FastAPI returns 401; sqlite rows indexed by "
        "name without a row factory; `Query(enum=...)`; `client.delete(json=...)`; importing `bcrypt`, which is not "
        "an allowed package.",
        "- **Breaks its own contract**: routes not under `/api`, register returning 400 on a repeat username the "
        "contract says is 200, protected endpoints answering without a token.",
        "- **alert() / placeholders**: the prompt forbids `window.alert`; Qwen and gpt-oss use it anyway.",
        "- **No files**: Kimi K2.7 spent its whole 48,000-token budget on hidden reasoning in two apps and on a "
        "too-long reply in a third.",
        "",
        "AgentForge sees the same kinds of mistakes from its builders; the difference is that its Reviewer reports "
        "them back and the builder fixes them, from a green checkpoint, up to 4 times.",
        "",
        "## Cost",
        "",
        f"The single-shot run cost **{money(d['oneshot_cost'])}** for 90 builds (budget $10). AgentForge's round 2 "
        f"cost {money(d['agentforge_cost'])} for 15. Per verified app AgentForge is {money(af['cost_per_verified'])}; "
        f"Kimi K2.7 Code, the strongest single shot, is {money(next(s['cost_per_verified'] for s in S if s['name'] == 'Kimi K2.7 Code'))} "
        "and takes far longer per reply. gpt-oss-120b is cheaper per verified app "
        f"({money(next(s['cost_per_verified'] for s in S if s['name'] == 'gpt-oss-120b'))}) because each call costs under a "
        "cent, but it delivers only the 3 simplest apps; AgentForge's extra cost buys the medium and hard apps.",
        "",
        "## Limitations",
        "",
        "- One sample per model and app; single-shot results vary from run to run.",
        "- A single shot gets no feedback by design; that is the comparison being made, not a flaw in the rivals.",
        "- Closed frontier models (GPT-5, Gemini 2.5/3) were not tested; their open-weight siblings were.",
        "- AgentForge's smart-notes run was cancelled at a pause and counts as a failure.",
        "",
        "Charts: `comparison.html`. Raw records: `results_oneshot.json`, `results_round2.json`. "
        "Script: `scripts/bench_oneshot.py`.",
    ]
    return "\n".join(out) + "\n"


REASONS = ["Verified", "Backend: invalid contract or code", "Backend: its own tests fail", "Backend: breaks its own contract",
           "Frontend: alert() / placeholders", "Frontend: does not compile", "No files (output budget spent)"]


def other(why: str) -> str:
    return why if why in REASONS else "Other"


def html(d: dict) -> str:
    data = {**d, "reasons": REASONS + ["Other"]}
    for s in data["systems"][1:]:
        for x in s["runs"].values():
            x["bucket"] = other(x["why"])
    return HTML.replace("__DATA__", json.dumps(data))


HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AgentForge vs Models</title>
<style>
:root {
  color-scheme: light;
  --page: #f6f6f4; --surface: #fcfcfb; --border: rgba(11,11,11,0.10);
  --text: #0b0b0b; --text-2: #52514e; --muted: #7a7974;
  --grid: #e1e0d9; --axis: #c3c2b7;
  --s1: #2a78d6; --rival: #a8a79f;
  --good: #0ca30c; --critical: #d03b3b; --warning: #fab219; --neutral: #a8a79f; --purple: #8a5cd6; --teal: #1a9e9e; --pink: #c8508f;
  --good-text: #006300; --cell-off: #ecebe6;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --page: #111110; --surface: #1a1a19; --border: rgba(255,255,255,0.10);
    --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86;
    --grid: #2c2c2a; --axis: #383835; --s1: #3987e5; --rival: #6b6a64; --neutral: #6b6a64;
    --good-text: #0ca30c; --cell-off: #262624;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --page: #111110; --surface: #1a1a19; --border: rgba(255,255,255,0.10);
  --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86;
  --grid: #2c2c2a; --axis: #383835; --s1: #3987e5; --rival: #6b6a64; --neutral: #6b6a64;
  --good-text: #0ca30c; --cell-off: #262624;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--page); color: var(--text);
  font: 14px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 1120px; margin: 0 auto; padding: 32px 16px 64px; }
h1 { font-size: 26px; margin: 0 0 6px; letter-spacing: -0.01em; }
h2 { font-size: 16px; margin: 0 0 2px; }
.lede { color: var(--text-2); max-width: 780px; margin: 0 0 24px; }
.sub { color: var(--muted); font-size: 13px; margin: 0 0 14px; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 16px; }
.tile, .card { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; }
.tile { padding: 14px 16px; }
.tile .k { color: var(--text-2); font-size: 12px; }
.tile .v { font-size: 28px; font-weight: 650; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; }
.tile .d { color: var(--muted); font-size: 12px; }
.grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(440px, 1fr)); gap: 16px; margin-bottom: 16px; }
@media (max-width: 520px) { .grid2 { grid-template-columns: 1fr; } }
.card { padding: 18px 18px 14px; overflow: hidden; margin-bottom: 16px; }
.grid2 .card { margin-bottom: 0; }
.legend { display: flex; flex-wrap: wrap; gap: 14px; font-size: 12px; color: var(--text-2); margin: 0 0 8px; }
.legend i { display: inline-block; width: 10px; height: 10px; border-radius: 3px; margin-right: 6px; vertical-align: -1px; }
svg { display: block; width: 100%; height: auto; overflow: visible; }
svg text { fill: var(--text-2); font-size: 11px; font-variant-numeric: tabular-nums; }
svg .val { fill: var(--text); font-weight: 600; }
svg .af { fill: var(--text); font-weight: 650; }
.mark { transition: opacity .12s; }
.mark:hover { opacity: .8; }
#tip { position: fixed; pointer-events: none; background: var(--surface); color: var(--text);
  border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; font-size: 12px;
  box-shadow: 0 6px 20px rgba(0,0,0,.15); opacity: 0; transition: opacity .1s; max-width: 300px; z-index: 9; }
#tip b { display: block; margin-bottom: 2px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 7px 8px; border-bottom: 1px solid var(--grid); white-space: nowrap; }
th { color: var(--muted); font-weight: 500; font-size: 12px; }
td.num, th.num { text-align: right; }
tr.af td { font-weight: 600; }
.tablewrap { overflow-x: auto; }
.foot { color: var(--muted); font-size: 12px; margin-top: 20px; max-width: 780px; }
</style>
</head>
<body>
<main>
<h1>AgentForge vs single-shot models</h1>
<p class="lede">The same 15 app requests, built once in a single reply by six other models, then scored by the same
11 deterministic checks AgentForge's Reviewer uses (contract, tests, typecheck, build). Verified means every check passes.</p>
<div class="tiles" id="tiles"></div>
<div class="card"><h2>Apps verified, out of 15</h2><p class="sub">AgentForge in blue; single-shot models in grey. Hover for cost and time.</p><svg id="c-ver"></svg></div>
<div class="card"><h2>Which apps each system delivered</h2><p class="sub">Green = verified. Hover a cell for why a build failed.</p><svg id="c-grid"></svg></div>
<div class="grid2">
  <div class="card"><h2>Cost per verified app</h2><p class="sub">Total spend ÷ apps verified. Models with no verified app have no bar.</p><svg id="c-cpv"></svg></div>
  <div class="card"><h2>Share of the 11 checks passed</h2><p class="sub">Single shots often get close; one broken check still means a broken app.</p><svg id="c-chk"></svg></div>
</div>
<div class="card"><h2>Why single-shot builds fail</h2><p class="sub">The first check each build broke, out of 15 builds per model.</p><div class="legend" id="lg-why"></div><svg id="c-why"></svg></div>
<div class="card"><h2>Summary</h2><div class="tablewrap"><table id="t-sum"></table></div></div>
<p class="foot">All models served by Nebius Token Factory at list prices; one sample per model and app; no retries or
feedback for single shots, by design. OpenAI and Google are represented by their open-weight models (gpt-oss-120b,
Gemma 3 27B); the closed GPT-5 and Gemini APIs were not reachable with the available keys. AgentForge's smart-notes run
was cancelled at a pause and counts as a failure.</p>
</main>
<div id="tip"></div>
<script>
const D = __DATA__;
const S = D.systems, NS = "http://www.w3.org/2000/svg";
const tip = document.getElementById("tip");
const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
function el(tag, attrs, parent, text) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (text != null) e.textContent = text;
  if (parent) parent.appendChild(e);
  return e;
}
function hover(e, html) {
  e.classList.add("mark");
  e.addEventListener("mousemove", ev => {
    tip.innerHTML = html; tip.style.opacity = 1;
    const x = Math.min(ev.clientX + 14, innerWidth - tip.offsetWidth - 8);
    tip.style.left = x + "px"; tip.style.top = (ev.clientY + 14) + "px";
  });
  e.addEventListener("mouseleave", () => tip.style.opacity = 0);
}
const money = x => x == null ? "n/a" : "$" + x.toFixed(3);
const color = s => s.kind === "agent" ? "var(--s1)" : "var(--rival)";

// tiles
const af = S[0], rivals = S.slice(1), best = rivals.reduce((a, b) => b.verified > a.verified ? b : a);
const nemo = rivals.find(s => s.name === "Nemotron 3 Super");
[["AgentForge verified", af.verified + "/15", "multi-agent, " + money(af.cost) + " total"],
 ["Best single shot", best.verified + "/15", best.name + " (" + best.maker.split(",")[0] + ")"],
 ["Nemotron 3 Super alone", (nemo ? nemo.verified : "–") + "/15", "the model AgentForge plans with"],
 ["AgentForge cost per app", money(af.cost_per_verified), "vs " + money(best.cost_per_verified) + " for " + best.name],
 ["Comparison spend", money(D.oneshot_cost), "90 single-shot builds, $10 budget"]]
  .forEach(([k, v, d]) => document.getElementById("tiles").insertAdjacentHTML("beforeend",
    `<div class="tile"><div class="k">${k}</div><div class="v">${v}</div><div class="d">${d}</div></div>`));

// horizontal bars helper
function hbars(id, rows, max, fmt, tipf, opts = {}) {
  const svg = document.getElementById(id), L = 150, W = 640, R = 70, bh = 22, gap = 10;
  const H = rows.length * (bh + gap) + 24;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const x = v => L + (W - L - R) * v / max;
  for (const t of opts.ticks || []) {
    el("line", {x1: x(t), x2: x(t), y1: 0, y2: H - 20, stroke: "var(--grid)"}, svg);
    el("text", {x: x(t), y: H - 6, "text-anchor": "middle"}, svg, opts.tickfmt ? opts.tickfmt(t) : t);
  }
  rows.forEach((r, i) => {
    const y = i * (bh + gap);
    el("text", {x: L - 10, y: y + bh / 2 + 4, "text-anchor": "end", class: r.s.kind === "agent" ? "af" : ""}, svg, r.s.name);
    if (r.v == null) { el("text", {x: L + 4, y: y + bh / 2 + 4}, svg, "none verified"); return; }
    const b = el("rect", {x: L, y, width: Math.max(2, x(r.v) - L), height: bh, rx: 4, fill: color(r.s)}, svg);
    hover(b, tipf(r.s));
    el("text", {x: x(r.v) + 6, y: y + bh / 2 + 4, class: "val"}, svg, fmt(r.v));
  });
}
const sumTip = s => `<b>${s.name}</b>${s.maker}<br>Verified ${s.verified}/15 · easy ${s.tiers.easy}, medium ${s.tiers.medium}, hard ${s.tiers.hard}<br>Total ${money(s.cost)} · per verified ${money(s.cost_per_verified)}<br>Median ${s.median_min.toFixed(1)} min per app`;
const byVer = [...S].sort((a, b) => b.verified - a.verified);
hbars("c-ver", byVer.map(s => ({s, v: s.verified})), 15, v => v + "/15", sumTip, {ticks: [0, 5, 10, 15]});
const cpv = [...S].sort((a, b) => (a.cost_per_verified ?? 1e9) - (b.cost_per_verified ?? 1e9));
const cmax = Math.max(...S.map(s => s.cost_per_verified || 0));
hbars("c-cpv", cpv.map(s => ({s, v: s.cost_per_verified})), cmax * 1.05, v => "$" + v.toFixed(3), sumTip,
      {ticks: [0, 0.1, 0.2, 0.3].filter(t => t <= cmax * 1.05), tickfmt: t => "$" + t.toFixed(2)});
const chk = rivals.slice().sort((a, b) => b.checks[0] / b.checks[1] - a.checks[0] / a.checks[1]);
hbars("c-chk", chk.map(s => ({s, v: 100 * s.checks[0] / s.checks[1]})), 100, v => v.toFixed(0) + "%",
      s => `<b>${s.name}</b>${s.checks[0]} of ${s.checks[1]} checks passed<br>but ${s.verified}/15 apps fully verified`,
      {ticks: [0, 25, 50, 75, 100], tickfmt: t => t + "%"});

// app x system grid
(function () {
  const svg = document.getElementById("c-grid"), L = 110, T = 64, cw = Math.floor((640 - L) / S.length), ch = 20, g = 3;
  const H = T + D.apps.length * (ch + g) + 4;
  svg.setAttribute("viewBox", `0 0 ${L + S.length * cw} ${H}`);
  S.forEach((s, j) => {
    const t = el("text", {x: L + j * cw + cw / 2, y: T - 10, "text-anchor": "middle", class: s.kind === "agent" ? "af" : ""}, svg);
    const parts = s.name.split(" ");
    const mid = Math.ceil(parts.length / 2);
    [parts.slice(0, mid).join(" "), parts.slice(mid).join(" ")].filter(Boolean).forEach((p, k, arr) =>
      el("tspan", {x: L + j * cw + cw / 2, dy: k === 0 ? (arr.length > 1 ? "-1.2em" : "0") : "1.2em"}, t, p));
  });
  D.apps.forEach(([a, tier], i) => {
    const y = T + i * (ch + g);
    el("text", {x: L - 10, y: y + ch / 2 + 4, "text-anchor": "end"}, svg, a);
    S.forEach((s, j) => {
      const r = s.runs[a];
      const c = el("rect", {x: L + j * cw + g / 2, y, width: cw - g, height: ch, rx: 4,
                            fill: r && r.verified ? "var(--good)" : "var(--cell-off)"}, svg);
      if (r) hover(c, `<b>${s.name} · ${a}</b>${tier} · ${r.verified ? "verified" : r.why}<br>${money(r.cost)} · ${r.min.toFixed(1)} min` +
                      (r.failed && r.failed.length ? `<br>failed: ${r.failed.join(", ")}` : ""));
      if (r && r.verified) el("text", {x: L + j * cw + cw / 2, y: y + ch / 2 + 4, "text-anchor": "middle", style: "fill:#fff;font-weight:600"}, svg, "✓");
    });
  });
  // tier separators
  [5, 10].forEach(k => el("line", {x1: 0, x2: L + S.length * cw, y1: T + k * (ch + g) - g / 2, y2: T + k * (ch + g) - g / 2, stroke: "var(--axis)", "stroke-dasharray": "3 3"}, svg));
})();

// failure reasons stacked
(function () {
  const cols = {"Verified": "var(--good)", "Backend: invalid contract or code": "var(--pink)", "Backend: its own tests fail": "var(--critical)",
    "Backend: breaks its own contract": "var(--warning)", "Frontend: alert() / placeholders": "var(--purple)",
    "Frontend: does not compile": "var(--teal)", "No files (output budget spent)": "var(--neutral)", "Other": "var(--axis)"};
  const used = D.reasons.filter(r => rivals.some(s => Object.values(s.runs).some(x => x.bucket === r)));
  document.getElementById("lg-why").innerHTML = used.map(r => `<span><i style="background:${cols[r]}"></i>${r}</span>`).join("");
  const svg = document.getElementById("c-why"), L = 150, W = 640, bh = 22, gap = 10, H = rivals.length * (bh + gap) + 24;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const x = v => L + (W - L - 20) * v / 15;
  [0, 5, 10, 15].forEach(t => el("text", {x: x(t), y: H - 6, "text-anchor": "middle"}, svg, t));
  rivals.forEach((s, i) => {
    const y = i * (bh + gap);
    el("text", {x: L - 10, y: y + bh / 2 + 4, "text-anchor": "end"}, svg, s.name);
    let acc = 0;
    used.forEach(r => {
      const apps = Object.entries(s.runs).filter(([, x]) => x.bucket === r).map(([a]) => a);
      if (!apps.length) return;
      const b = el("rect", {x: x(acc) + 1, y, width: x(acc + apps.length) - x(acc) - 2, height: bh, rx: 3, fill: cols[r]}, svg);
      hover(b, `<b>${s.name}: ${r}</b>${apps.length} app${apps.length > 1 ? "s" : ""}: ${apps.join(", ")}`);
      if (x(acc + apps.length) - x(acc) > 16) el("text", {x: (x(acc) + x(acc + apps.length)) / 2, y: y + bh / 2 + 4, "text-anchor": "middle", style: "fill:#fff;font-weight:600"}, svg, apps.length);
      acc += apps.length;
    });
  });
})();

// table
document.getElementById("t-sum").innerHTML =
  `<tr><th>System</th><th>Built by</th><th class="num">Verified</th><th class="num">Easy</th><th class="num">Medium</th><th class="num">Hard</th><th class="num">Checks</th><th class="num">Total cost</th><th class="num">Per verified</th><th class="num">Median time</th></tr>` +
  S.map(s => `<tr class="${s.kind === "agent" ? "af" : ""}"><td>${s.name}</td><td>${s.maker}</td><td class="num">${s.verified}/15</td><td class="num">${s.tiers.easy}/5</td><td class="num">${s.tiers.medium}/5</td><td class="num">${s.tiers.hard}/5</td><td class="num">${s.checks ? Math.round(100 * s.checks[0] / s.checks[1]) + "%" : "–"}</td><td class="num">${money(s.cost)}</td><td class="num">${money(s.cost_per_verified)}</td><td class="num">${s.median_min.toFixed(1)} min</td></tr>`).join("");
</script>
</body>
</html>
"""


def main() -> None:
    d = load()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "COMPARISON.md").write_text(markdown(d), encoding="utf-8")
    (OUT / "comparison.html").write_text(html(d), encoding="utf-8")
    (OUT / "results_oneshot.json").write_text(
        (ROOT / "data" / "bench_oneshot" / "results.json").read_text(encoding="utf-8"), encoding="utf-8")
    for s in d["systems"]:
        print(f"{s['name']:<17} {s['verified']}/15  {money(s['cost'])}  per verified {money(s['cost_per_verified'])}  "
              f"median {s['median_min']:.1f} min  checks {s['checks']}")
    print(OUT)


if __name__ == "__main__":
    main()
