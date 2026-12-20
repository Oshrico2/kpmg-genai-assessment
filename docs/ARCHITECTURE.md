# Architecture

## Services

| Service | Port | Owns | Holds credentials for |
|---|---|---|---|
| **Extraction** (FastAPI) | 8001 (loopback) | upload validation, OCR adapters, safe document, extraction prompt, evidence check, restoration, validation report | Azure Document Intelligence |
| **Chat** (FastAPI, stateless) | 8002 (loopback, browser-reachable) | conversation flow, profile validation, tools, request-local PII map, retrieval, grounding check, state envelope | — |
| **AI Gateway** (FastAPI) | 8003 (internal network only) | native `AsyncAzureOpenAI` adapter, second egress guard, routing, bounded retries, live budget ledger, usage/cost | Azure OpenAI |
| **Streamlit UI** | 8501 (loopback) | 5 views; hosts the browser-memory chat component | — |

One monorepo, four independently runnable processes (own entrypoint, Dockerfile, health checks, HTTP contract).
`shared/` is a library (contracts, privacy primitives, logging), not a service; there is no shared user store.

```mermaid
flowchart TD
  subgraph Browser
    C[chat component - JS memory: phase, profile, history]
  end
  subgraph Local stack
    UI[Streamlit :8501]
    EX[Extraction :8001]
    CH[Chat :8002]
    GW[AI Gateway :8003 internal]
    KB[(knowledge/index: records.json + vectors.npy, read-only)]
  end
  UI -->|component iframe| C
  C -->|POST /v1/chat - full state| CH
  UI -->|POST /v1/extract| EX
  EX -->|original bytes| DI[Azure Document Intelligence]
  EX -->|masked layout + schema| GW
  CH -->|masked messages, tools, query text| GW
  CH --> KB
  GW -->|chat.completions / embeddings| AO[Azure OpenAI]
```

## Why three services (and not more)

- **Chat** must be a stateless microservice (explicit requirement) and scales on concurrent conversations.
- **Extraction** has a different load profile (large uploads, long OCR polling) and its own cloud credentials; it can
  be deployed/scaled independently of chat.
- **AI Gateway** centralizes the one thing both share and that is risky/expensive: model access. It is the only holder
  of Azure OpenAI keys, applies a second privacy guard, routing policy, retries and the live budget, and produces
  uniform usage metrics. It never performs domain actions (tools are executed by Chat; validation by the origin).
- Not split further: RAG, privacy, logging and validation are libraries inside the services that need them. Extra
  network hops would add latency and failure modes without isolating anything meaningful.

## Request flows

**Extraction** — `POST /v1/extract` (multipart):
1. Content sniffing (magic bytes + parser), size/page limits → typed errors (415/413/422).
2. OCR: Azure DI `prebuilt-layout` with the `ocrHighResolution` add-on (live; plain layout if the add-on is
   unavailable or switched off) or PDF text layer / recorded replay (mock) → normalized `Layout`
   (pages, lines, words with 0..1000 boxes and confidences, selection marks).
3. `build_safe_document`: printed labels stay visible; every filled token becomes a request-local opaque reference
   (`[[D7_k3f9]]`) with OCR provenance and confidence; digit-box runs grouped (8 → DD/MM/YYYY); checkbox labels
   attached deterministically.
4. Gateway call (`purpose=extract`, strict `json_schema` of the exact form, GPT-4o).
5. `restore_with_evidence`: every value must be composed of this request's OCR references (+ separators) or a selected
   checkbox label → restored locally; anything else is rejected to `""`. Deterministic format checks.
6. Bounded second attempt: an escalation to GPT-4o when a run started on mini (comparison strategy) and the output
   was schema-invalid, contained untraceable values, or evidence for an empty field exists in the expected location;
   and one corrective round when a personal-details value contradicts its printed column header. The attempt with
   fewer conflicts / evidence rejections wins.
7. Response: `data` (exact canonical JSON) + `validation` (per-field status, warnings, OCR stats, model route).

**Chat** — `POST /v1/chat` with `{state, event, message, locale}`:
1. Re-validate the untrusted state (strict schema, profile values re-checked, phase preconditions, HMAC-bound
   confirmation for `qa`). Invalid client values are cleared, forged phases downgraded.
2. `collect/review`: sanitize current + phase history (request-local RefMap), build `CONTEXT_JSON` (field statuses +
   reference legend, no values), run the native tool loop (≤ 4 rounds): `update_user_profile`, `validate_user_profile`,
   `request_confirmation`, `confirm_user_profile`. Tools resolve references locally and return value-free results.
3. `confirm` event (button) or `confirm_user_profile` (only after an explicit affirmation detected in code) →
   `phase=qa` + confirmation token.
4. `qa`: sanitize question, embed via Gateway, filter KB to the validated HMO+tier, cosine top-k above threshold,
   QA prompt with only those sources (+ optional `search_medical_services` tool, ≤ 2 rounds), JSON answer with
   `source_ids`; validate citations and numbers; one escalation, then a deterministic source-quoting fallback.
5. Return `reply`, the next `state` (browser replaces its copy), `sources`, `events`, `fieldStatus`, `requestId`.

## Browser-only conversation state

Streamlit's `st.session_state` lives on the Python server, so it does not satisfy "session data client-side". The
chat UI is a small plain-JS custom component (`frontend/components/chat_browser`) that keeps `phase/profile/history`
in JavaScript memory, calls the Chat API directly (`fetch`, exact CORS allowlist, no credentials) and never sends
chat content back to Python, web storage, cookies or URLs. A stable component key prevents remounts on Streamlit
reruns (verified in E2E). Reload or navigation clears the conversation (documented in the UI).

## Scaling and concurrency

- All I/O is async (FastAPI + HTTPX/SDK async clients with pooled connections). Bounded concurrency: Gateway
  semaphore (`GATEWAY_MAX_CONCURRENCY`), Chat turn semaphore, Extraction OCR semaphore; per-request deadlines.
- Chat holds no per-user memory, so any replica can serve any turn (verified by an E2E backend restart mid-
  conversation and an integration test across two app instances). Set `CHAT_STATE_SECRET` identically on replicas.
- Read-only shared resources only: KB index (NumPy array, write-protected), config, client pools, anonymous metrics.
- The live budget ledger is single-instance by design (a protective demo cap, not an org-wide budget).

## Failure modes

| Failure | Behavior |
|---|---|
| Provider 429/5xx/timeout | bounded jittered retries honoring `Retry-After` within a total deadline; then typed 429/503/504 |
| Auth / deployment not found | no retry; `PROVIDER_AUTH` / `PROVIDER_NOT_FOUND` naming the config field |
| Malformed model output | extraction: one escalation, then 502; QA: escalation, then deterministic source quote |
| Privacy guard finding or guard error | fail closed: 422 `PRIVACY_BLOCKED`, nothing sent |
| Budget reached / live disabled | 429 `BUDGET_EXCEEDED` / 503 `LIVE_DISABLED`; no silent mock fallback |
| KB index missing / mode mismatch | 503 `INDEX_MISSING` / `INDEX_MODE_MISMATCH` (checked against the Gateway's config-only `/ready` before the billed query embedding); `/ready` shows `degraded`, `gateway_mode`, `index_matches_gateway` |
| Gateway unreachable | 503 `PROVIDER_UNAVAILABLE` from origin service |

## Why no database / vector DB / extra infrastructure

The KB is 348 small records: an in-memory NumPy matrix gives exact cosine search in microseconds and is rebuilt
deterministically. User state is required to be client-side. Metrics are bounded local files. Adding a DB, Redis or a
vector service would add operational surface without benefit for this scope (and contradict the statelessness goal).
