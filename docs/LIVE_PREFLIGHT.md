# Live Azure preflight

A bounded smoke test of the four Azure deployments. Everything below is **opt-in** and capped. (The project's own
live evaluations are listed in [EVALUATION.md](EVALUATION.md).)

## Step 0 — config-only preflight (free, no network)

```bash
make preflight        # python -m scripts.azure_preflight
```

Checks presence/format of endpoints, keys, API versions and deployment names, and prints only redacted values.
"OK" means *well-formed*, not *valid at the provider*.

## Step 1 — bounded live preflight (≤ 4 billed calls, synthetic inputs only)

```bash
python -m scripts.azure_preflight --live --max-requests 4 --i-have-owner-approval
```

| # | Call | Input | Output cap | Verifies |
|---|---|---|---|---|
| 1 | GPT-4o mini chat + native tool | "Call echo_color with the color blue." | 20 tokens | auth, deployment name, API version, tool calling |
| 2 | GPT-4o chat + `json_schema` structured output (falls back to `json_object` once if unsupported) | `Return {"ok":"yes"}` | 20 tokens | deployment, structured-output support |
| 3 | ADA 002 embedding | "synthetic preflight text" | — | deployment, vector dimension (expect 1536), finite values |
| 4 | Document Intelligence `prebuilt-layout` | committed synthetic form `evals/fixtures/forms/syn_he_partial.pdf` (1 page, fake data) | — | auth, model id, polling, pages/words/selection marks |

Notes: step 2 may issue one extra call if `json_schema` is rejected (fallback) — 5 calls worst case.
Token usage is tiny (≈ 30–60 input tokens per chat call). Exact unit prices for this resource/region were not
verified, so cost is reported as **unknown**; the call count is the hard cap. Results (status, latency, token
counts — no content, no secrets) are written to `evals/reports/live/preflight.json` (git-ignored).

## Step 2 — separate later approvals (not requested yet)

| Scope | Calls (upper bound) | Notes |
|---|---|---|
| Live KB index build (ADA 002) | 22 embedding calls (348 records, batches of 16) | one-time; reused afterwards |
| Live extraction eval | per strategy: 8 synthetic docs (+3 supplied examples) × (OCR 1 + chat 1–2) | run `smart` first; `mini_only`/`full_only` for comparison |
| Live chat/QA eval | ~40 turns × 1–4 chat calls + 1 embedding per QA turn | capped by `LIVE_MAX_REQUESTS` |
| Live UI demo | as configured in `LIVE_MAX_REQUESTS` | Gateway refuses calls once the ledger reaches the cap |

## How live mode is enforced

- `AI_MODE=live` **and** `ENABLE_LIVE_AZURE=true` **and** `LIVE_MAX_REQUESTS>0` are all required; otherwise the
  Gateway refuses (`LIVE_DISABLED` / `BUDGET_EXCEEDED`). The ledger (`var/ledger/usage_ledger.json`) persists across
  restarts. OCR has its own cap `LIVE_MAX_OCR_REQUESTS` in the Extraction service.
- No silent fallback to mock in live mode. Health/readiness endpoints never call Azure.
