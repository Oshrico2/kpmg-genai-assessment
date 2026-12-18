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
| `extract_v2` | `services/extraction/app/prompts/extract_v2.md` | map masked layout references to the exact form, using `near_labels` (v1 kept for comparison) |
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
- **OCR normalization learned from live DI output:** 8-digit words are split into DD/MM/YYYY references; digit-only
  word groups in a segment are joined; Hebrew gershayim/geresh normalized for label matching; single characters and
  short tokens at pre-printed positions count as printed text.
- **Layout hints (`near_labels`, prompt v2):** each value segment carries the printed label above it (column header:
  largest horizontal overlap first — centered boxes such as the two top date boxes — else right-edge alignment because
  RTL field boxes extend left), to its right on the same row and below it.
  Added after error attribution showed 43/49 live errors were mapping (not OCR) errors.
- **Evidence rule for literal words:** a literal word inside a value is accepted only if it is visible in the same OCR
  segment as the value's references; copied label text before/after the references is trimmed (warning).
- **Routing/escalation (measured policy):** every form goes to GPT-4o in one call. Round 2: smart cost ≈ mini + 4o
  for ≈ 4o quality on dense forms; round 4: mini escalated on 6/6 sparse forms and the 4o attempt was always selected. One escalation, only from mini, when the
  output fails the schema, a value was rejected by the evidence check, or an anchored field is empty although an
  unused value segment sits where its value normally is. The escalated attempt is preferred unless it has more
  evidence rejections (never "whoever filled more fields"). Comparison runs use `strategy=mini_only|full_only`.

## Part 2 — collection with native tools

| Tool | Behavior (code-enforced) |
|---|---|
| `update_user_profile(fields)` | allow-listed keys; names/ID/age/card must be **references minted from the user's messages in this request**; enums normalized (HE/EN synonyms); validated; idempotent within a request; any change bumps `profileRevision` and invalidates review/confirmation; returns only updated/invalid(+reason code)/missing |
| `validate_user_profile()` | statuses only |
| `request_confirmation()` | only if complete & valid → `phase=review`, review snapshot = current revision; UI renders values locally |
| `confirm_user_profile()` | only in review for the current revision **and** the raw user message is an explicit affirmation (deterministic lexicon, no negation/correction content) |

Each user message carries a value-free inline note listing the digit count of every number reference
(`[[D3]]=2 digits`); a rejection caused by a wrong reference returns `reference_digits`/`expected_digits` so the model
retries in the same turn, and counts as an objective error for one escalation (added after the live eval showed mini
putting the age reference into `idNumber`).

**Deterministic ID/card correction safeguards** (added after a live intermittent failure):
1. *Stale invalid reference:* if the model sets `idNumber`/`cardNumber` from an older message's reference whose value
   fails validation while the latest message contains fresh 9-digit reference(s), the tool rejects it as
   `stale_invalid_reference` listing the latest-message references (tokens only) → same-turn retry + one escalation.
2. *Post-turn validation guard:* before a collection turn ends, code checks the user's own text in the sanitized latest
   message (never the inline legend) for every explicit, valid value that was not stored — HMO/tier/gender words
   (tier only with a tier cue or next to an HMO name, so "כסף" = money is ignored), an age reference with an age cue
   ("age", "גיל", "בן"/"בת", "years old"), ID/card references with their nearest cue ("ID", "ת.ז", "זהות" / "card",
   "כרטיס"). Negated mentions ("not Maccabi") and conflicting values are left to the model. It gives the model ONE
   bounded extra round with a value-free note listing all such fields (normalized enum names, opaque references).
   The model still performs the update; if it does not, the profile stays incomplete, review is not reached and the
   assistant asks again (fail safe). Added for the ID-correction failure and generalized after a live multi-field
   omission (age/HMO/tier dropped from one message).
Regression tests reproduce the failure modes with a scripted model (`tests/integration/test_chat_id_correction.py`,
`tests/integration/test_chat_multifield.py`: stale reuse, omission, multi-field omission, stubborn model, correction
during review, detection rules); disabling either layer makes them fail.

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
  cosine ranking with stable tie-break → top-4 above a threshold (mock 0.10; live **0.765**, calibrated on 36 labeled
  queries — ADA-002 in-/out-of-scope scores overlap, so off-topic questions are also handled by the prompt and checks). No evidence → the model says the information is not in the knowledge base. Short follow-ups are expanded
  with the previous question.
- **Answer validation:** cited ids ⊆ provided sources; every number/percentage in the answer must appear in the cited
  sources; otherwise one escalation, then a deterministic answer quoting the top sources. Citations are displayed with
  file + service + tier.

## Routing, budgets, tokens

| Purpose | Initial | Escalation (allowed reasons) |
|---|---|---|
| `collect_user` | mini | `tool_protocol_error` |
| `qa` | mini; full if `complexity=complex` (long/multi-question) | `ungrounded_answer` |
| `extract` | **GPT-4o for every form** (measured: mini escalated on 6/6 sparse forms and never changed the output) | `schema_invalid`, `evidence_unmapped` (only when a run starts on mini, e.g. `mini_only`) |
| embeddings | ADA-002 | none |

No router LLM. Retries: transient only (429/5xx/timeout), jittered exponential, `Retry-After` honored, total deadline.
Input estimate cap (`GATEWAY_MAX_INPUT_TOKENS`), output caps per purpose, concurrency semaphore. Usage is taken
from the provider response; missing usage stays `null`; cost is computed only with configured verified prices
(else `unknown`). Live ledger caps billed requests (persists across restarts).
