# KPMG GenAI Developer Assessment

Two Azure-backed capabilities in one Python monorepo, with privacy by design:

1. **Form 283 field extraction** — Azure Document Intelligence (`prebuilt-layout`) → local privacy masking →
   Azure OpenAI (structured output) → evidence-checked local restoration → the **exact 35-field JSON** plus a
   separate accuracy/completeness validation report. PDF and JPG, Hebrew or English.
2. **Stateless HMO medical-services chatbot** — the LLM collects the user's profile through native tool calling
   (validated in code), shows a read-only review for explicit confirmation, then answers questions grounded in the
   six supplied HTML files, filtered to the user's HMO and membership tier. All conversation state lives in the
   browser tab's memory; the Chat microservice keeps nothing between requests.

```mermaid
flowchart LR
  UI[Streamlit UI :8501] -->|upload| EX[Extraction :8001]
  UI --> B[Browser chat memory - JS component]
  B -->|full state + message| CH[Chat - stateless :8002]
  CH -->|next state + reply + sources| B
  EX -->|original file - required OCR| DI[Azure Document Intelligence]
  EX -->|masked layout refs| GW[AI Gateway :8003 internal]
  CH -->|masked prompts / tools / query| GW
  CH --> KB[(Local KB index - NumPy)]
  GW -->|native openai SDK| AO[Azure OpenAI: GPT-4o mini, GPT-4o, ADA-002]
```

| Doc | Content |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | services, flows, trust boundaries, scaling, failure modes |
| [docs/AI_DESIGN.md](docs/AI_DESIGN.md) | prompts, tools, structured output, RAG, routing, validation |
| [docs/SECURITY.md](docs/SECURITY.md) | privacy model, threat model, residual risks |
| [docs/API.md](docs/API.md) | endpoint contracts, errors, examples |
| [docs/EVALUATION.md](docs/EVALUATION.md) | metrics, method, measured results (mock vs live) |
| [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md) | traceability of every requirement to code and evidence |
| [docs/DECISIONS.md](docs/DECISIONS.md) | ADRs and trade-offs |
| [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md) | 5–10 minute interviewer demo |
| [docs/LIMITATIONS.md](docs/LIMITATIONS.md) | known gaps and future work |
| [docs/LIVE_PREFLIGHT.md](docs/LIVE_PREFLIGHT.md) | bounded live Azure checks |

## Quick start (offline mock mode — no keys, no network, no cost)

Requirements: Python **3.12**, `make`. (Docker optional.)

```bash
git clone git@github.com:Oshrico2/kpmg-genai-assessment.git && cd kpmg-genai-assessment
make install                      # .venv + pinned dependencies (requirements/dev.txt)
cp .env.example .env              # defaults: AI_MODE=mock, live disabled
# Place the original assignment files locally (they are not in git, see "Assignment data" below), then:
make index                        # builds the local KB index with offline mock vectors
make run                          # Gateway :8003, Extraction :8001, Chat :8002, UI http://localhost:8501
```

Without the original files the app still runs: use the committed synthetic forms in `evals/fixtures/forms/` for
extraction, and build a synthetic KB index with `python -m knowledge.build_index --src tests/fixtures/kb`.

**Mock mode is clearly labeled in the UI and API (`mode: "mock"`).** It uses a PDF-text-layer OCR, recorded OCR
replay for the synthetic JPGs, a deterministic mock LLM that speaks the same native tool-calling protocol, and
lexical mock embeddings. It demonstrates the workflows, privacy guards and state machine — it is **not** evidence of
model quality.

### Docker Compose

```bash
make index                        # the chat container mounts knowledge/index read-only
docker compose up --build         # UI http://localhost:8501 (ports bound to 127.0.0.1; gateway not published)
```

## Live Azure mode (pre-provisioned resources only)

1. Fill `.env` **locally** from the assignment email (never paste secrets anywhere else):

   | Variable | Meaning |
   |---|---|
   | `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_API_VERSION` | Azure OpenAI resource (Gateway only) |
   | `AZURE_OPENAI_CHAT_MINI_DEPLOYMENT` / `_FULL_DEPLOYMENT` / `_EMBEDDINGS_DEPLOYMENT` | deployment **names** of GPT-4o mini, GPT-4o, ADA-002 |
   | `AZURE_OPENAI_EMBEDDINGS_ENDPOINT` / `_API_KEY` | optional, if embeddings live on another resource |
   | `AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT` / `_API_KEY` / `_API_VERSION` / `_MODEL_ID` | Document Intelligence (Extraction only; model `prebuilt-layout`) |
   | `AI_MODE=live`, `ENABLE_LIVE_AZURE=true` | both required for any live call |
   | `LIVE_MAX_REQUESTS`, `LIVE_MAX_OCR_REQUESTS` | hard caps on billed LLM/embedding and OCR calls (ledger persists) |
   | `PRICE_*` | optional verified unit prices; otherwise costs are reported as `unknown` |
   | `GATEWAY_INTERNAL_TOKEN`, `CHAT_STATE_SECRET` | internal service token; HMAC key binding confirmations (set for multi-replica) |

2. `make preflight` — config-only check (no network, redacted output).
3. Bounded live preflight (≤ 5 calls, synthetic inputs): see [docs/LIVE_PREFLIGHT.md](docs/LIVE_PREFLIGHT.md).
4. Build the live index once (22 embedding calls), with the Gateway running in live mode:
   `python -m knowledge.build_index --live --confirm-live --out knowledge/index_live`. It is reused until sources,
   parser or deployment change. With `KNOWLEDGE_INDEX_DIR` unset, Chat follows `AI_MODE` (live → `knowledge/index_live`);
   restart Chat after changing either. `make verify-index` checks offline what Chat will load. A mock index with a live
   gateway is refused with `INDEX_MODE_MISMATCH` before any billed embedding call, and `/ready` shows `degraded`.
   (Docker Compose: `KNOWLEDGE_INDEX_HOST_DIR=./knowledge/index_live`.)
5. `make run` — the UI banner switches to **LIVE**. There is no silent fallback to mock.

**Measured live results** (owner-approved capped runs, see [docs/EVALUATION.md](docs/EVALUATION.md)): extraction exact
match on answerable fields **0.956 across 15 documents** (precision 0.935, false-fill 4.3%), **0.985 on 3 unseen
hold-out scans**, blank form fully empty; chat collection 27/27 fields with 4/4 reviews (final suite); retrieval hit@4 1.0 with zero results outside
the user's HMO/tier; manual-testing replay (names, bare answers, rule-text PII, small talk) 11/12 live, the failed case 3/3 after its fix, 0 identity values in 51 outgoing requests; follow-up retrieval (HE/EN, 22 cases): expected record first in 18/18 with KB-grounded expansion vs 11/18 in the sources before, 0 results outside the user's HMO/tier; off-topic questions declined; live UI smoke test passed (screenshots in `docs/screenshots/`).

## Assignment data

The original `phase1_data/*.pdf` and `phase2_data/*.html` are **not committed** (redistribution not confirmed).
Copy them from `Home-Assignment-GenAI-KPMG-<sha>.zip` into `phase1_data/` and `phase2_data/` keeping the exact file
names (see the README in each folder). Synthetic, committable equivalents live in `evals/fixtures/` and
`tests/fixtures/kb/`.

## Tests and evaluations

```bash
make check        # ruff lint+format check + 144 offline unit/integration tests (no credentials)
make e2e          # Playwright browser tests against locally started mock services (needs `playwright install chromium`)
make evals        # offline mock evaluations -> evals/reports/ (+ private reports for the supplied examples)
python scripts/secret_scan.py --all   # secrets / sensitive-path scan
python scripts/check_sanitized.py     # no personal values in metrics/reports; no supplied-form values in git
```

CI (GitHub Actions) runs lint, secret scan, tests, mock evals, `pip-audit`, browser E2E and a Docker Compose build +
smoke test — all offline.

## Repository layout

```text
services/ai_gateway   sole Azure OpenAI caller: guard, routing, retries, budget, usage, mock provider
services/extraction   upload validation, DI OCR adapters, safe document, prompt, evidence checks, validation
services/chat         stateless orchestrator, tools, profile validation, RAG retrieval, prompts
shared/               contracts, privacy (refs, sanitizer, guard), observability, form-283 knowledge
knowledge/            HTML parser, glossary, index builder (index output is git-ignored)
frontend/             Streamlit app (5 views) + plain-JS browser-memory chat component
evals/                synthetic fixtures, ground truth, runners, reports
tests/                unit, integration, e2e (Playwright)
scripts/              preflight, secret scan, local run helpers
```

## Example (synthetic)

```bash
curl -s -F file=@evals/fixtures/forms/syn_en_full.pdf http://127.0.0.1:8001/v1/extract | jq '.data.firstName, .validation.filled_fields'
curl -s -X POST http://127.0.0.1:8002/v1/chat -H 'Content-Type: application/json' \
  -d '{"state":{},"message":"Hi, I am Dana Cohen, 34, female","locale":"en"}' | jq '.reply, .fieldStatus'
```

## Limitations (summary)

Mock results are not model-quality evidence; live results come from small capped samples and two post-eval changes
were not re-measured live. Local
masking is best-effort (uncommon names in unusual phrasing, OCR errors). The demo has no authentication; browser
state is not proof of identity or entitlement. See [docs/LIMITATIONS.md](docs/LIMITATIONS.md).
