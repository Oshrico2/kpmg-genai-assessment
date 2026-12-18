# PROGRESS

Status legend: ✅ done & verified · 🟡 partial · ⏳ pending · ⛔ blocked (needs owner approval)

## Milestone 0 — Setup and risk reduction
- ✅ Assignment source located (`Home-Assignment-GenAI-KPMG-caf77ef…zip` in project root, git-ignored). All 11 files
  (readme + 4 PDFs + 6 HTML) byte-verified; README read in full; no conflict with the master plan.
- ✅ GitHub identity verified: `gh` authenticated as **Oshrico2** (personal). Repo-local commit identity set to the
  Oshrico2 noreply address (global work identity not used). Private repo `Oshrico2/kpmg-genai-assessment` created.
- ✅ Strict `.gitignore` (env, assignment data, uploads, logs, metrics, index, private evals) before first commit.
- ⏳ Service scaffolds, mock adapters, browser-memory component PoC, test harness, preflight script.

## Approvals needed from the owner (no secrets in chat)
1. Fill local `.env` from the assignment email (see `.env.example`) — values are never needed in chat.
2. Explicit bounded approval for a live Azure preflight (proposal in `docs/LIVE_PREFLIGHT.md`, once written).

## Environment notes
- Python 3.12.16 venv (`.venv`). Docker is **not installed** on this machine → Compose is verified in CI only.
