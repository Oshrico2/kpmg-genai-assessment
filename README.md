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

## Quick start (live Azure — about two minutes)

Requirements: Python **3.12** and `make`. (Docker is optional.) The assignment's sample forms (`phase1_data/`), its
knowledge base (`phase2_data/`) and a prebuilt ADA-002 index of that knowledge base (`knowledge/index_live/`) are in
the repository, so nothing has to be copied or built.

```bash
git clone https://github.com/Oshrico2/kpmg-genai-assessment.git && cd kpmg-genai-assessment
make install                 # .venv + pinned dependencies
cp .env.example .env         # then fill in the FOUR values marked REQUIRED (from the assignment e-mail)
make run                     # checks the configuration, then starts everything: http://localhost:8501
```

The four required values:

| Variable | Value |
|---|---|
| `AZURE_OPENAI_ENDPOINT` | Azure OpenAI resource root, `https://<name>.openai.azure.com` |
| `AZURE_OPENAI_API_KEY` | its key |
| `AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT` | Document Intelligence resource root, `https://<name>.cognitiveservices.azure.com` |
| `AZURE_DOCUMENT_INTELLIGENCE_API_KEY` | its key |

Everything else has a working default: deployment names `gpt-4o`, `gpt-4o-mini`, `text-embedding-ada-002` and API
version `2024-10-21` (change them in `.env` only if your deployments are named differently), safety caps of 500 model
calls and 50 OCR calls, English UI. `make run` stops with a readable message if a required value is missing; the UI
banner shows **LIVE**. There is no silent fallback to mock.
If ports 8001–8003 / 8501 are busy: `PORT_OFFSET=100 make run` (UI on http://localhost:8601).

**Try it**

- *Document Extraction*: upload `phase1_data/283_ex1.pdf` (or `ex2`, `ex3`, any filled form 283 as PDF/JPG) → the
  exact 35-field JSON and a validation report next to it.
- *Healthcare Chat*: write freely, in English or Hebrew, e.g. `Hi, I'm Dana Cohen, 34, female, ID 123456789, Maccabi
  gold, card 987654321` → review card → confirm → `Which dental benefits do I have?` / `כמה הנחה יש על טיפולי שורש?`
- Language: the sidebar switch (and the button in the chat header) toggles **English / עברית** at any time.

### Offline mock mode (no keys, no network, no cost)

```bash
make run-mock                # works without a .env file
```

Mock mode is clearly labeled in the UI and API (`mode: "mock"`). It uses a PDF-text-layer OCR, recorded OCR replay
for the synthetic JPGs, a deterministic mock LLM that speaks the same native tool-calling protocol, and lexical mock
embeddings. It demonstrates the workflows, privacy guards and state machine — it is **not** evidence of model quality.

### Docker Compose

```bash
cp .env.example .env         # fill the four REQUIRED values (live), then:
docker compose up --build    # UI http://localhost:8501 (ports bound to 127.0.0.1; the Gateway is not published)
```

Mock mode with Compose: `make index && AI_MODE=mock KNOWLEDGE_INDEX_HOST_DIR=./knowledge/index docker compose up --build`.
Compose is built and smoke-tested in CI; it was not run on the development machine (no Docker installed).

## Configuration reference

All settings live in `.env` (template: [.env.example](.env.example)); environment variables override the file.

| Variable | Default in `.env.example` | Meaning |
|---|---|---|
| `AI_MODE`, `ENABLE_LIVE_AZURE` | `live`, `true` | both are required for any Azure call; `AI_MODE=mock` is fully offline |
| `AZURE_OPENAI_CHAT_MINI_DEPLOYMENT` / `_FULL_DEPLOYMENT` / `_EMBEDDINGS_DEPLOYMENT` | `gpt-4o-mini` / `gpt-4o` / `text-embedding-ada-002` | deployment **names** |
| `AZURE_OPENAI_API_VERSION` | `2024-10-21` | verified with these deployments |
| `LIVE_MAX_REQUESTS` | `500` | hard cap on billed chat + embedding calls (ledger in `var/ledger/`, survives restarts; delete the file or raise the number to continue) |
| `LIVE_MAX_OCR_REQUESTS` | `50` | hard cap on billed Document Intelligence calls per Extraction-service start |
| `AZURE_DOCUMENT_INTELLIGENCE_HIGH_RES` | `true` | `ocrHighResolution` add-on (measured benefit, see results); falls back to plain layout if the resource rejects it |
| `CHAT_COLLECT_MODEL` | `full` | profile collection on GPT-4o (`mini` = GPT-4o mini with escalation); Q&A starts on mini, extraction uses GPT-4o |
| `CHAT_STRICT_ID_CHECKSUM` | `false` | the assignment asks for a valid 9-digit ID: any 9 digits are accepted; `true` also enforces the Israeli check digit |
| `UI_DEFAULT_LANG` | `en` | first-load language (`en` / `he`) |
| `PRICE_*` | empty | optional verified unit prices; otherwise costs are reported as `unknown` |
| `GATEWAY_INTERNAL_TOKEN`, `CHAT_STATE_SECRET` | empty | optional internal token; HMAC key binding confirmations (set for multi-replica) |

Other commands: `make preflight` (config-only check, redacted output), `make verify-index` (offline check of the
index Chat will load), `make index-live` (rebuild the ADA-002 index: 22 embedding calls, only needed if the HTML
files or the embedding deployment change). A mock index next to a live Gateway is refused with `INDEX_MODE_MISMATCH`
before any billed call. Bounded live smoke test of the four Azure deployments: [docs/LIVE_PREFLIGHT.md](docs/LIVE_PREFLIGHT.md).

## Measured live results

Owner-approved, capped runs on the pre-provisioned Azure resources; details, method and history in
[docs/EVALUATION.md](docs/EVALUATION.md). Samples are small — treat the numbers as measurements, not guarantees.

| What | Result |
|---|---|
| Extraction, 15 documents (3 supplied sample forms, 8 synthetic PDF/JPG, 3 unseen hold-out scans, blank form) | **0.991** exact match on answerable fields (314/317), precision 0.972, false-fill 3.4% (7/208); previous round 0.956 |
| The 3 supplied sample forms | **91/91** fields correct, 0 false fills (previous round 85/91) |
| Unseen hold-out scans | 0.985 (67/68); the one document with errors re-run after its fix: 30/30 |
| Blank form | all 35 fields empty |
| OCR: `ocrHighResolution` vs plain layout (6 documents, OCR level) | sample PDFs 83/83 text values readable vs 79/83 (phone digit boxes); JPG scans unchanged (79/80 both) |
| Chat collection (final full suite, earlier round) | 27/27 fields, 4/4 reviews; explicit confirmation enforced |
| Collection model, unlabelled ID/card answers (3 scenarios, each once) | GPT-4o 3/3 in 6 calls; GPT-4o mini 3/3 in 9 calls, 2 of them rescued by a GPT-4o round → GPT-4o is the default |
| Retrieval | hit@4 1.0, 0 results outside the user's HMO/tier; follow-ups (HE/EN): expected record first in 18/18 |
| Broad and other-plan questions (HE + EN, 4 cases, each once) | 4/4: every service of the category listed; other-plan questions answered for the user's own plan, no other-plan number |
| Privacy | 0 identity values in the outgoing requests of the manual-testing replay (51 requests) |
| Owner's manual test through the UI (9 forms) | 314/315 fields; the one false fill (apartment number repeated as entrance) is fixed by a column-header rule and re-checked live: 4 forms, 140/140 |
| Live regression of the manual chat findings (HE + EN, each once) | 8/8 cases pass (no claim without a source, polite refusal instead of an error, answer in the language of the question); the three fixes were also confirmed through the browser UI in Live mode |

Screenshots: [docs/screenshots/](docs/screenshots/) — `ui_*.png` (current UI, mock mode), `dashboard_*.png`
(live figures incl. the manual test and the regression round), `live_chat_fixes_*.png` (final live browser run), `live_*.png` (live smoke test of an earlier round).

## Assignment data

`phase1_data/` (blank form 283 + three filled examples) and `phase2_data/` (six HTML knowledge-base files) are the
assignment's own files, committed unchanged (byte-identical to the assignment archive) so that a fresh clone runs.
They belong to the assignment's author and are included only so the submission can be reviewed and run.
Synthetic test fixtures made for this project live in `evals/fixtures/`
and `tests/fixtures/kb/`; ground-truth labels of the supplied examples stay local (`evals/private/`).

## Tests and evaluations

```bash
make check        # ruff lint+format check + 409 offline unit/integration tests (no credentials)
make e2e          # 7 Playwright browser tests against locally started mock services (needs `playwright install chromium`)
make evals        # offline mock evaluations -> evals/reports/
python scripts/secret_scan.py --all   # secrets / sensitive-path scan
python scripts/check_sanitized.py     # no personal values in metrics/reports; no supplied-form values in text files
python scripts/compare_extraction.py EXPECTED.json ACTUAL.json   # field-by-field check of a downloaded result
```

CI (GitHub Actions) runs lint, secret scan, tests, mock evals, `pip-audit`, browser E2E and a Docker Compose build +
smoke test — all offline, never with credentials.

## Repository layout

```text
services/ai_gateway   sole Azure OpenAI caller: guard, routing, retries, budget, usage, mock provider
services/extraction   upload validation, DI OCR adapters, safe document, prompt, evidence checks, validation
services/chat         stateless orchestrator, tools, profile validation, RAG retrieval, prompts
shared/               contracts, privacy (refs, sanitizer, guard), observability, form-283 knowledge
knowledge/            HTML parser, glossary, index builder, prebuilt ADA-002 index (index_live/)
phase1_data/          the assignment's blank form and three filled examples (unchanged)
phase2_data/          the assignment's six HTML knowledge-base files (unchanged)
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

Mock results are not model-quality evidence; live results come from small capped samples, most scenarios ran once,
and the last fixes of the submission round were verified on the affected cases only. High-resolution OCR was
measured on 6 of the 15 evaluation documents. Local masking is best-effort (uncommon names in unusual phrasing, OCR
errors). The demo has no authentication; browser state is not proof of identity or entitlement.
See [docs/LIMITATIONS.md](docs/LIMITATIONS.md).
