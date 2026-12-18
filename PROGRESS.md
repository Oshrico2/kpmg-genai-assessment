# PROGRESS

Status legend: ✅ done & verified · 🟡 partial · ⏳ pending · ⛔ needs owner approval

## Milestones
| Milestone | Status | Evidence |
|---|---|---|
| M0 setup & risk reduction | ✅ | private repo (Oshrico2), strict .gitignore, browser-memory PoC E2E incl. backend restart |
| Part 1 extraction | ✅ offline / ⏳ live quality | 35-leaf schema test, PDF+JPG E2E, evidence check, mock eval |
| Part 2 collection + review/confirm | ✅ offline / ⏳ live dialogue quality | tool-loop/state tests, 15 parallel users, E2E |
| Part 2 Q&A + RAG | ✅ offline (mock index) / ⏳ live index | 324-record parser, scope filter tests, retrieval eval |
| Gateway, routing, budget, observability | ✅ | unit/integration tests, metrics pages |
| Docs, CI, Compose | ✅ written; CI see below | docs/, .github/workflows/ci.yml |

## Live Azure (owner-approved scopes only)
- 2026-12-18: bounded preflight approved (≤5 calls) → **4 calls, 4/4 OK**: mini tool call, 4o json_schema, ADA-002
  1536-d, DI prebuilt-layout on a synthetic form. API version 2024-10-21. Cost: unknown (prices not verified).
- ⛔ Not yet approved: live KB index (22 embedding calls), live extraction eval, live chat eval, model comparison.

## Commands
`make check` · `make e2e` · `make evals` · `make preflight` · `python scripts/secret_scan.py --all`

## Assignment source
ZIP `Home-Assignment-GenAI-KPMG-caf77ef…zip` (project root, git-ignored); readme + 4 PDFs + 6 HTML byte-verified.

## Decisions / changes vs plan
- Presidio not used (Hebrew support); allowlist/denylist/cue masking instead (DECISIONS ADR-B).
- Blank-form label vocabulary committed (ADR-D) — owner may veto.
- Docker not installed locally → Compose verified in CI only.

## Next
Owner approval for live index + live evals; calibrate live RAG threshold; run model comparison.
