# AI design

## SDKs and capabilities (verified live)

- `openai==3.73.0` → `AsyncAzureOpenAI` (chat completions with native `tools`, `response_format=json_schema`,
  embeddings). `azure-ai-documentintelligence==1.0.2` → async `DocumentIntelligenceClient.begin_analyze_document`.
- No LangChain/LlamaIndex/agent frameworks/MCP. Tool loops, routing and retrieval are plain Python.
- Live preflight (owner-approved, 4 calls, synthetic input, API version `2024-10-21`): GPT-4o mini native tool call ✅,
  GPT-4o strict `json_schema` structured output ✅ (no fallback needed), ADA-002 1536-d finite vector ✅,
  DI `prebuilt-layout` (pages/words/selection marks) ✅. If `json_schema` is ever rejected the adapter downgrades once
  to `json_object` and Pydantic still validates strictly.
- Note: `openai>=3` uses its own HTTP stack (`httpx2`); timeouts use `openai.Timeout` (caught by a unit test).

## Prompts (versioned files, three independent prompts)

| Prompt | File | Purpose |
|---|---|---|
| `extract_v1` | `services/extraction/app/prompts/extract_v1.md` | map masked layout references to the exact form |
| `collect_user_v1` | `services/chat/app/prompts/collect_user_v1.md` | LLM-managed profile collection with tools |
| `qa_v1` | `services/chat/app/prompts/qa_v1.md` | grounded Q&A from filtered sources, JSON answer + `source_ids` |

All prompts: treat inputs as untrusted data, never invent values, empty/"not available" over guessing, reply in the
user's language (Hebrew/English). Prompt versions are sent to the Gateway and recorded in eval reports.

## Part 1 — extraction

- **Input to the model:** `DOCUMENT_JSON` — segments `{id, box (0..1000), kind: label|value|mixed, text}` where filled
  values are references (`[[W12_ab3d]]`, `[[D7_ab3d]]`) and separators stay visible; checkboxes `{selected, label}`
  with labels attached deterministically (the box sits right of its label in this RTL form).
- **Output:** strict `json_schema` mirroring the exact 35-leaf object (all strings, all keys required,
  `additionalProperties: false`). Values must be built from references/separators or a selected checkbox label.
- **Evidence check & restoration** (`validation.py`): untraceable text, foreign/hallucinated references and
  unselected options → `""` + `rejected_unsupported`. Otherwise restore locally and record evidence refs and min OCR
  confidence. Present-but-invalid values (10-digit ID, 31/02, 25:61) are kept verbatim with warnings — never "fixed".
- **Signature convention:** the content written on the signature line (`חתימה`), if any; never the applicant name from
  another line; no biometric verification.
- **Routing/escalation:** mini first; one escalation to GPT-4o when (a) output fails the schema, (b) any value was
  rejected by the evidence check, or (c) an anchored field is empty although an unused value segment sits where that
  field's value normally is. A stronger model is not asked to "recover" text OCR did not read. Best attempt by score
  (filled − 2×rejected) wins. Model comparison runs use `strategy=mini_only|full_only`.

## Part 2 — collection with native tools

| Tool | Behavior (code-enforced) |
|---|---|
| `update_user_profile(fields)` | allow-listed keys; names/ID/age/card must be **references minted from the user's messages in this request**; enums normalized (HE/EN synonyms); validated; idempotent within a request; any change bumps `profileRevision` and invalidates review/confirmation; returns only updated/invalid(+reason code)/missing |
| `validate_user_profile()` | statuses only |
| `request_confirmation()` | only if complete & valid → `phase=review`, review snapshot = current revision; UI renders values locally |
| `confirm_user_profile()` | only in review for the current revision **and** the raw user message is an explicit affirmation (deterministic lexicon, no negation/correction content) |

The LLM decides what to ask and when (any order, several fields per message, corrections); the server never runs a
question script. A **Confirm** button sends a typed `confirm` event with the shown revision (stale revisions refused).
Tool loop: ≤ 4 rounds, ≤ 4 calls per round, `parallel_tool_calls=false`, unknown tools/args → protocol error result;
repeated protocol errors → one escalation (`tool_protocol_error`).

## Part 2 — Q&A and RAG ("metadata-filtered semantic RAG")

- **Parsing:** BeautifulSoup over the six files; one table each (service × HMO); cells split on `<strong>tier:</strong>`
  markers → **324 benefit records** (6 files × 6 services × 3 HMOs × 3 tiers) + 18 HMO contact records + 6 category
  overviews. Stable IDs like `dentel_services:r2:maccabi:gold`; exact text preserved; English labels for categories/
  services from a curated glossary (labels only). Parser warnings on any structural surprise.
- **Index:** `records.json` + L2-normalized `vectors.npy` + `manifest.json` (source SHA-256s, parser version,
  embedding mode/deployment alias, dimension). Reused if the fingerprint matches. Live = ADA-002 via the Gateway;
  mock = lexical feature hashing (labeled).
- **Query:** deterministic filter to the **validated** HMO and tier (plus tier-agnostic contact/overview records) →
  cosine ranking with stable tie-break → top-4 above a threshold (mock 0.10; live 0.74, to be calibrated on the live
  index). No evidence → the model says the information is not in the knowledge base. Short follow-ups are expanded
  with the previous question.
- **Answer validation:** cited ids ⊆ provided sources; every number/percentage in the answer must appear in the cited
  sources; otherwise one escalation, then a deterministic answer quoting the top sources. Citations are displayed with
  file + service + tier.

## Routing, budgets, tokens

| Purpose | Initial | Escalation (allowed reasons) |
|---|---|---|
| `collect_user` | mini | `tool_protocol_error` |
| `qa` | mini; full if `complexity=complex` (long/multi-question) | `ungrounded_answer` |
| `extract` | mini; full if very large layout | `schema_invalid`, `evidence_unmapped` |
| embeddings | ADA-002 | none |

No router LLM. Retries: transient only (429/5xx/timeout), jittered exponential, `Retry-After` honored, total deadline.
Input estimate cap (`GATEWAY_MAX_INPUT_TOKENS`), output caps per purpose, concurrency semaphore. Usage is taken
from the provider response; missing usage stays `null`; cost is computed only with configured verified prices
(else `unknown`). Live ledger caps billed requests (persists across restarts).
