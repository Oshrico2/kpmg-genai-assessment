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
| `extract_v3` | `services/extraction/app/prompts/extract_v3.md` | map masked layout references to the exact form, using `near_labels`; column headers decide table fields, signature / job type / section 5 rules, unlabelled margin text is not a value (v1, v2 kept for comparison) |
| `collect_user_v6` | `services/chat/app/prompts/collect_user_v6.md` | LLM-managed profile collection with tools (v6: read-back of an assumed ID/card order, swap tool; the swap was verified manually by the owner in live mode) |
| `qa_v4` | `services/chat/app/prompts/qa_v4.md` | grounded Q&A from filtered sources, follow-up interpretation, complete lists for broad questions, other-plan questions answered for the user's own plan, search before "not found", explicit answer language, JSON reply with `status` (`answer` / `not_found` / `clarify` / `other`) + `answer` + `source_ids` (v4: live regression of 8 cases, each once - see EVALUATION) |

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
  segment as the value's references; copied label text before/after the references is trimmed (warning), while a
  visible non-label character directly next to the references (an initial such as "D.") is kept.
- **OCR:** `prebuilt-layout` with the `ocrHighResolution` add-on by default (measured, ADR-N); a resource that
  rejects the add-on is read once more with plain layout and the report carries a warning.
- **Document building (submission round):** a printed label glued to a mark by OCR ("חתימהX") stays template text;
  words of one value that OCR returns as separate lines are joined when they sit on one row under the same column
  header (keeps the reading order of left-to-right values in this right-to-left form) and never across headers;
  the printed part of a mixed run ("<time> כאשר עבדתי ב") is row-label evidence for the value to its left; single
  stray characters are not label evidence; selection marks that are not one of the form's options (list bullets of
  the explanatory page) do not cause a page to be sent.
- **Deterministic cross-checks after the model (ADR-O):** phone numbers with their complete length that do not
  start with 0 get the leading 0 restored and flagged; a personal-details value mapped to a field although it is
  printed under another field's column header triggers one corrective round (`label_conflict`) with a value-free
  note, and is flagged `label_mismatch` if the model does not change it; one OCR reference returned in two
  single-cell table fields is kept only in the field of its column header (`duplicate_of_other_column`, no model
  call).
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
| `swap_id_and_card_numbers()` | exchanges the stored ID and card number when the user says they are the wrong way round; both must be stored; in strict mode the new ID must pass the check digit, otherwise nothing changes; idempotent within a request |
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

**Conversation context & partial updates** (round 7, after manual testing found unsaved review corrections, reverts
to superseded values, unrecognized bare answers and leaked hints such as "age (0 digits)"):
1. *Preserve validated fields:* a field that already holds a valid value changes only if the proposed value comes from
   the user's **latest** message (its reference was minted from that message, the enum word is mentioned in it, or a
   literal name occurs in it). Superseded references from older messages (an earlier age, a rejected ID) are ignored
   and returned as `kept`, not as `invalid`, so the model never re-announces an old error. Swapping two stored values
   between paired fields (first/last name, ID/card) in one call is allowed. Missing fields may still be filled from
   older messages (missing-field recovery).
2. *Pending questions:* code reads the assistant's previous message (locally) and lists the fields it asked for, in
   order — question sentences win over statements; during collection only non-valid fields count, during review a
   question may ask for a correction of a valid field. The list is sent as `CONTEXT_JSON.awaiting_answer_for` (field
   names only) and used by the validation guard to map bare answers one-to-one by order and type (9 digits →
   ID/card, 1–3 digits → age, word references → names, enum words). More values than asked fields, or a value that
   fits none, stay with the model (it asks).
3. *Privacy-layer fixes that made bare answers mappable:* space-separated values (`000000018 012345678`,
   `41 000000018`) become separate references (short groups such as `050-123 4567` / `000 000 018` stay one value);
   Hebrew prefix-hyphens (`ל-41`) are no longer masked as a separate word reference (the source of "0 digits");
   filler after a name cue (`is`, `actually`, `שלי`, `הוא`, `בעצם`) neither becomes part of the name nor ends the cue.
4. *Internal feedback stays internal:* a wrong-kind reference gets a word hint without a digit count; tool results
   carry a note that reason codes/references/digit counts are internal; the restored reply is cleaned of such jargon.
5. *Mid-turn re-masking:* a value stored during a turn (e.g. a common-word name accepted literally) is masked in all
   messages before the next round, so the egress guard does not block the turn.
6. *Review refresh:* when a change leaves the profile complete outside review, the refreshed read-only summary (new
   revision) is shown — a correction is always visible for explicit confirmation even if the model forgets
   `request_confirmation`. Confirmation itself is unchanged (explicit approval of the current revision only).
7. *Bare ID/card order (after the live run):* the inline note after the latest user message also states the fields
   the previous question asked for, in order; a bare 9-digit reference that the order maps to one field but the model
   assigns to the other is rejected as `answer_order_mismatch` with the expected field (same-turn retry, one
   escalation); the order is trusted only if every mapped value passes validation. The validation guard's single
   extra round runs on GPT-4o (`escalation:unapplied_user_values`), because mini ignored the note twice live.
8. *Rule phrases in the assistant's own history (round 8):* the assistant's earlier messages are re-sanitized with
   the same masking except that fixed validation-rule phrases ("9 digits", "9-digit", "9 ספרות", "0-120", "between 0
   and 120", "בין 0 ל-120") and rule words ("digits", "check digit", "ספרת ביקורת") stay literal. Before, "a card
   number is 9 digits" reached the model as "[[D3]] [[W5]]"; the model copied the only 9-digit reference in the legend
   (the user's ID) into the rule and restoration printed the ID. User messages keep the strict policy (every number
   masked); profile values and numbers echoed by the assistant are still masked. Defense in depth: restoration never
   prints a >2-digit reference directly before a digit-count unit — it prints the count instead.
9. *Unlabeled ages (round 8):* age questions include Hebrew possessive/inverted forms ("מה גילך", "כמה אתה בן",
   "years old"); request sentences ("Please tell me your age.", "אשמח לדעת את גילך") count next to questions while
   acknowledgements ("I saved your ID.") still do not; "גילי", "turning", "yo" are age cues; a single bare 1-3 digit
   number is the age when age was asked for, or — in collection, in a message made only of values — when age is
   still missing (age is the only 1-3 digit field). The model still performs the update (guard note).
10. *Missing-field status (round 8):* the note after the latest user message states the fields still missing
   (computed in code); the prompt makes that note and the latest tool result the only source of truth about what is
   saved, so the model no longer tracks completeness from older turns' wording or claims an unsaved value was saved.

11. *Names and bare IDs (owner's live transcript):* a multi-word known name is masked with one reference per word
   (previously one reference for the whole name, which the model could neither split nor correct); two names answering
   "what is your first name?" while the last name is missing map to first + last name (the guard used to put both into
   firstName); a restated stored name is never proposed for the other name field (it produced first = last = full
   name); the same two words restated when asked for the last name split a merged first name. What the message
   answers is judged against the profile at the START of the turn (live: the model had already stored both names as
   the last name in the same turn, and the guard saw a "valid" last name). A bare 9-digit number
   while both ID and card are missing is mapped only if exactly one field accepts it (with
   `CHAT_STRICT_ID_CHECKSUM=true`: it fails the ID checksum -> card); otherwise - always in the default mode, where
   any 9 digits are a valid ID - the note tells the model it WAS given and to store it from context or ask which.
12. *Conversation (v4):* small talk is answered briefly and warmly before collecting; related fields are asked
   together; internal steps are never narrated ("updated successfully").

13. *ID rule (submission round):* the assignment asks for a valid 9-digit ID, so any 9 digits are accepted; the
   Israeli check digit is an opt-in (`CHAT_STRICT_ID_CHECKSUM`, request-scoped). Unlabelled ID + card answers:
   the check digit is evidence (exactly one of two bare numbers is a valid ID number -> it is the ID, whatever the
   order; the value-free note after the message tells the model the mapping); otherwise the asked order is used
   and the tool result carries `order_assumed`, which makes the assistant say which number it saved as which.
   `swap_id_and_card_numbers` (no arguments, validated in code, review refreshed) handles "it's the other way
   round"; the words needed to say that are kept readable by the masking allowlist.
14. *Model (submission round):* collection runs on GPT-4o (`CHAT_COLLECT_MODEL=full`); measured head-to-head, mini
   needed the guard's GPT-4o round in 2 of 3 unlabelled-answer scenarios. `mini` keeps the escalation design above.

Prompt `collect_user_v6` states the conversation, name, partial-update, pending-question, internal-feedback and
code-status rules.
Tests: `tests/integration/test_chat_context.py` (shared scenario set `evals/fixtures/chat_context_cases.py`: 8 fields ×
HE/EN review corrections, 7 bare-answer cases, 2 revert cases; plus scripted "live failure mode" models); a mutation
check disabling each of the 9 fixes makes at least one test fail.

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
  queries — ADA-002 in-/out-of-scope scores overlap, so off-topic questions are also handled by the prompt and checks). No evidence → the model says the information is not in the knowledge base.
- **Category completion (submission round, ADR-P):** when retrieval found evidence, the remaining services of the
  best hit's category for the same HMO and tier are appended (ranked by the same query vector; a category has six
  services per plan). Broad questions ("which dental benefits do I have?") get the whole category instead of a
  top-4 slice; an off-topic question still gets nothing because completion only runs after a hit above the
  threshold. `RAG_EXPAND_CATEGORY=false` switches it off.
- **Context-aware query rewriting (round 9):** previously any question under 6 words was embedded *together with* the
  previous question; after a question about another service the old topic dominated the single vector and the newly
  named service fell out of the top-4 (owner, Maccabi silver: "ומה לגבי טיפולי שורש?" → "not available"; mock space:
  rank 4 at the cut-off). Now `rewrite_queries` (deterministic, sanitized text only, references removed) builds:
  (1) the current question with its conversational lead-in stripped ("and what about X?" / "ומה לגבי X?" → "X?");
  (2) for follow-ups (short, "and/what about/ומה/וגם" lead-ins, pronouns) also "previous question + current".
  A follow-up that names a service keeps its standalone query primary; a follow-up without a topic of its own
  ("וכמה טיפולים?", "what does it include?", "ומה במסלול זהב?") leads with the contextual query. Out-of-scope
  safeguard: if the current question's topic words do not occur in the knowledge base ("ומה לגבי מזג האוויר מחר?",
  "האם חיסון שפעת כלול?"), no contextual query is added, so the previous topic never lends it evidence. Both queries
  go in ONE embedding request; each search uses the same HMO/tier filter and threshold; `merge_hits` keeps the primary
  query's top-3 first, then the contextual additions (≤ 6 sources).
- **KB-grounded query expansion (round 9, live finding):** ADA-002 embeds short Hebrew service names poorly ("טיפולי
  שורש" lands near alternative-medicine "treatments": root-canal record rank 13–30 for every Hebrew phrasing). Every
  query that names a KB service (Hebrew name by light stem with optional prefixes, English label/aliases with plurals)
  gets that service's canonical bilingual KB label and category appended ("… | טיפולי שורש (Root canal treatment) |
  מרפאות שיניים"); built from the read-only records (36 services, 0 cross-matches; ambiguous single English words such
  as "pregnancy" are not keys), applied in `_retrieve` to every query including the model's own tool searches. Only
  public KB text is added; off-topic, ambiguous and plan-only questions are never expanded. Live: expected record first
  in 18/18 cases (legacy 11/18 in the sources). Prompt `qa_v3`: interpret follow-ups, check the
  sources under any name and call `search_medical_services` before saying a named service is unavailable, clarify
  genuinely ambiguous questions, list every service for broad questions, and answer other-HMO/tier questions for
  the user's own plan while naming that plan and never stating another plan's benefit.
- **Answer validation:** cited ids ⊆ provided sources; every number/percentage in the answer must appear in the cited
  sources (list ordinals such as "1." are layout and are ignored); otherwise one escalation, then a deterministic
  answer quoting the top sources. Citations are displayed with file + service + tier.

## Routing, budgets, tokens

**Answer acceptance (Q&A, deterministic, `_answer_problems`).** The model labels every reply. A reply with status
`answer` - or without a known status - is shown only if it cites at least one retrieved source, cites only
retrieved sources, and every number in it appears in the cited sources; so a question with no retrieved source can
never be answered with a benefit claim. `not_found` is replaced by the application's own sentence naming the user's
plan. `clarify` and `other` (greeting, declined request) may not contain figures. Every reply must be in the
language of the question (`answer_language`, derived in code from the message). One rejected reply gets one
corrective GPT-4o round; a second rejection is replaced by the closest knowledge-base entries or "not found" - except
a properly cited answer whose only problem is the language, which is kept. The check is structural: it does not
judge whether a cited source really supports a sentence without numbers.

**Provider content filter.** Azure may refuse a request (HTTP 400, code `content_filter`) or withhold a completion.
The Gateway reports this as `CONTENT_FILTERED` without retrying; the Chat service answers with a polite refusal and
returns the state it received, so the refused message never enters the history.

| Purpose | Initial | Escalation (allowed reasons) |
|---|---|---|
| `collect_user` | **GPT-4o** (`CHAT_COLLECT_MODEL=full`, measured); with `mini`: GPT-4o mini | with `mini`: `tool_protocol_error`, `unapplied_user_values` |
| `qa` | mini; full if `complexity=complex` (long/multi-question) | `ungrounded_answer` |
| `extract` | **GPT-4o for every form** (measured: mini escalated on 6/6 sparse forms and never changed the output) | `schema_invalid`, `evidence_unmapped` (only when a run starts on mini, e.g. `mini_only`); one same-model corrective round on `label_conflict` |
| embeddings | ADA-002 | none |

No router LLM. Retries: transient only (429/5xx/timeout), jittered exponential, `Retry-After` honored, total deadline.
Input estimate cap (`GATEWAY_MAX_INPUT_TOKENS`), output caps per purpose, concurrency semaphore. Usage is taken
from the provider response; missing usage stays `null`; cost is computed only with configured verified prices
(else `unknown`). Live ledger caps billed requests (persists across restarts).
