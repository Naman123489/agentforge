# AgentForge system benchmark

Real applications built end to end through the AgentForge API: the Planner writes the plan and OpenAPI contract, the Backend and Frontend agents build against it, the deterministic Reviewer and browser visual QA verify, all on the production model profile (Nemotron 3 Super + Beam). An app counts as **verified** only when every required check passes; each verified app was then re-checked independently (pytest, the contract test and `npm run build` re-run from scratch).

**Spend: $5.23 of the $7 budget** (router cost estimates; the guard never starts a run unless its full $0.75 cap still fits).

Charts: open `benchmark.html` in any browser.

## Round 1

Before the toolchain fix. Two parallel `npm install`s shared one npm cache and silently skipped Rollup's Windows native package, so `vite build` could not start in 13 of 15 apps; a cached install stamp kept the broken `node_modules` through all 4 retries. This measures the environment bug, not the agents.

| Metric | Result |
|---|---|
| Apps verified | **0/15** (0%); 0/15 of apps that ran to the end |
| Independently re-verified | 0/0 |
| Approved on the first review | 0/15 |
| Cost | $3.93 |
| Median build time, verified apps | n/a |
| Verified apps contain | 0 API endpoints, 0 lines of code, 0/0 required checks passed |

| Tier | Verified | Avg cost | Avg time |
|---|---|---|---|
| easy | 0/5 | $0.277 | 10.1 min |
| medium | 0/5 | $0.234 | 8.8 min |
| hard | 0/5 | $0.275 | 9.1 min |

| App | Tier | Outcome | Re-verified | Checks | Endpoints | Lines | Cost | Time |
|---|---|---|---|---|---|---|---|---|
| todo | easy | Toolchain: npm install race | - | 14/15 | 6 | 0 | $0.278 | 8.9 min |
| contacts | medium | Toolchain: npm install race | - | 14/15 | 6 | 0 | $0.314 | 11.6 min |
| ecommerce | hard | Toolchain: npm install race | - | 13/15 | 11 | 0 | $0.416 | 12.1 min |
| bookmarks | easy | Toolchain: npm install race | - | 14/15 | 6 | 0 | $0.300 | 10.3 min |
| kanban | medium | Toolchain: npm install race | - | 14/15 | 7 | 0 | $0.284 | 11.0 min |
| saas-dashboard | hard | Toolchain: npm install race | - | 14/15 | 8 | 0 | $0.304 | 12.1 min |
| recipes | easy | Toolchain: npm install race | - | 14/15 | 7 | 0 | $0.241 | 9.2 min |
| event-booking | medium | Builder asked for a contract change | - | 0/0 | 10 | 1,303 | $0.052 | 2.5 min |
| finance | hard | Toolchain: npm install race | - | 14/15 | 7 | 0 | $0.280 | 10.5 min |
| habits | easy | Toolchain: npm install race | - | 14/15 | 7 | 0 | $0.267 | 10.2 min |
| smart-notes | medium | Toolchain: npm install race | - | 14/15 | 4 | 0 | $0.260 | 9.3 min |
| arcade | hard | Toolchain: npm install race | - | 14/15 | 8 | 0 | $0.324 | 9.4 min |
| reading-list | easy | Toolchain: npm install race | - | 14/15 | 7 | 0 | $0.300 | 11.7 min |
| helpdesk | medium | Toolchain: npm install race | - | 14/15 | 8 | 0 | $0.259 | 9.5 min |
| learning | hard | Builder asked for a contract change | - | 0/0 | 11 | 1,427 | $0.050 | 1.5 min |

## Round 2

After the fix (installs serialised, Rollup's native binding probed, broken installs rebuilt). All 15 apps ran; the suite was paused once for a user build, and smart-notes was cancelled at that pause.

| Metric | Result |
|---|---|
| Apps verified | **9/15** (60%); 9/14 of apps that ran to the end |
| Independently re-verified | 9/9 |
| Approved on the first review | 8/15 |
| Cost | $1.30 ($0.144 per verified app) |
| Median build time, verified apps | 2.9 min |
| Verified apps contain | 58 API endpoints, 16,257 lines of code, 144/144 required checks passed |

| Tier | Verified | Avg cost | Avg time |
|---|---|---|---|
| easy | 5/5 | $0.068 | 3.2 min |
| medium | 2/5 | $0.078 | 2.9 min |
| hard | 2/5 | $0.114 | 5.8 min |

| App | Tier | Outcome | Re-verified | Checks | Endpoints | Lines | Cost | Time |
|---|---|---|---|---|---|---|---|---|
| todo | easy | Verified | yes | 16/16 | 6 | 1,543 | $0.058 | 2.4 min |
| contacts | medium | Verified | yes | 16/16 | 8 | 1,823 | $0.067 | 2.8 min |
| ecommerce | hard | Planner: plan rejected | - | 0/0 | 12 | 0 | $0.022 | 1.4 min |
| bookmarks | easy | Verified | yes | 16/16 | 7 | 1,672 | $0.110 | 5.2 min |
| kanban | medium | Planner: plan rejected | - | 0/0 | 11 | 0 | $0.023 | 1.4 min |
| saas-dashboard | hard | Reviewer rejected | - | 15/16 | 8 | 0 | $0.293 | 16.6 min |
| recipes | easy | Verified | yes | 16/16 | 7 | 2,072 | $0.063 | 2.9 min |
| event-booking | medium | Builder asked for a contract change | - | 0/0 | 8 | 1,801 | $0.068 | 2.1 min |
| finance | hard | Verified | yes | 16/16 | 7 | 1,897 | $0.135 | 5.7 min |
| habits | easy | Verified | yes | 16/16 | 5 | 1,579 | $0.056 | 2.9 min |
| smart-notes | medium | Cancelled at pause | - | 16/16 | 4 | 1,626 | $0.119 | 3.7 min |
| arcade | hard | Verified | yes | 16/16 | 4 | 2,092 | $0.096 | 3.4 min |
| reading-list | easy | Verified | yes | 16/16 | 7 | 1,789 | $0.053 | 2.5 min |
| helpdesk | medium | Verified | yes | 16/16 | 7 | 1,790 | $0.112 | 4.3 min |
| learning | hard | Planner: plan rejected | - | 0/0 | 10 | 0 | $0.023 | 1.7 min |

## What the failures were

- **Toolchain: npm install race** (round 1, 13 apps): fixed in `engine/agents/frontend_checks.py`.
- **Planner: plan rejected** (round 2: kanban, ecommerce, learning): the deterministic validator stopped the run before any code was written, for $0.02 each. kanban's tasks described endpoints in prose but listed none; the same gap failed a user build and was fixed during this round (`assign_uncovered_endpoints` in `engine/planner/validate.py`). ecommerce's contract was not a usable OpenAPI document; learning's tasks named an endpoint missing from its own contract and it had no frontend task.
- **Builder asked for a contract change** (event-booking in both rounds, learning in round 1): the builder found a real contract inconsistency and stopped rather than guess.
- **Reviewer rejected** (saas-dashboard, round 2): the backend failed the contract test after 4 attempts.

Raw records with run ids, per-model usage and tokens: `results_round1.json`, `results_round2.json`. Reproduce with `scripts/bench_system.py --budget <usd> --out <folder>`.
