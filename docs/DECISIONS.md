# Architecture decision records

Approved decisions (owner design review) are recorded with the implementation choices made under them.

| # | Decision | Choice | Alternatives considered | Trade-off |
|---|---|---|---|---|
| 01 | Scope strategy | Required features first, then measured enhancements | feature-first / minimal | more engineering, all mandatory paths done first |
| 1.1 | Model use | Deterministic routing decided by measurement: extraction and profile collection on GPT-4o, Q&A on GPT-4o mini with one bounded escalation; comparable evals (`mini_only` / `full_only`, `CHAT_COLLECT_MODEL`) | 4o everywhere; mini everywhere; router LLM | needs evals to justify; no extra router call |
| 02/2.1 | Services | Extraction, Chat, AI Gateway + Streamlit in a monorepo | one backend; more microservices | extra hop/latency vs. clear credential and load isolation |
| 03 | Stack | Python, FastAPI, async I/O, direct SDKs | Flask; sync | — |
| 04 | UI | Streamlit for both parts + plain-JS component for chat | Gradio; React app | component needed for true browser-side state |
| 05 | Privacy | Local masking with request-local refs, minimization, double egress guard | send raw text; external PII service | over-masking possible; residual risk documented |
| 06 | Retrieval | Metadata-filtered semantic RAG (ADA-002 + NumPy) | BM25/hybrid; vector DB; full-KB prompt | tiny KB → exact filter + cosine is enough |
| 07 | Chat orchestration | Native tool calling, deterministic validation | hardcoded wizard; agent framework | LLM decides flow; code decides validity |
| 08 | Extraction validation | Evidence-traceable values, ground truth, targeted escalation | trust model output; always 4o | — |
| 09 | State | Browser memory only | server sessions; localStorage | reload clears conversation (by design) |
| 10 | Observability | Allowlisted JSON logs, correlation IDs, local metrics + dashboard | external SaaS | single-host metrics |
| 11 | Quality | Pytest + Playwright + native eval runners; live gated | LLM-as-judge everywhere | small labeled sets |
| 12 | Delivery | Docker Compose + GitHub Actions; repository with the assignment data and a prebuilt index so a fresh clone runs | k8s/terraform | local only |
| 13 | UX | Unified bilingual UI, 5 views, RTL/LTR | — | — |
| 14 | Docs | Full English docs, traceability, ADRs | — | — |

## Implementation ADRs

**ADR-A: Opaque references instead of hashing or redaction.** Tokens (`[[D3_k7q2]]`) carry kind + counter + random
nonce. Hashes of 9-digit IDs are brute-forceable; plain redaction would prevent the LLM from mapping values to fields.
References let the model *route* values without *seeing* them; local code restores and validates.

**ADR-B: Allowlist-based masking for free text.** Hebrew name NER is not reliably available locally; instead unknown
words are masked by default (frequent-word allowlist via `wordfreq` + domain terms − name denylist + name cues +
known values). Over-masking rare words is preferred to leaking names. Q&A uses a larger allowlist plus KB vocabulary
and stems so service names survive.

**ADR-C: Mask entire value regions in documents.** Document values (including narratives/diagnoses) are masked token
by token unless they are printed form labels; the model sees structure and geometry, never content.

**ADR-D: Label vocabulary derived from the blank form is committed.** `shared/forms/form283_labels.json` lists printed
label words and the positions of pre-printed digits of the public blank form 283 (no filled values). It is
regenerable with `scripts/build_form_template.py`.

**ADR-E: HMAC-bound confirmation token.** Statelessness means the client could claim `phase=qa`. The server issues an
HMAC over (profile, revision) only after explicit confirmation; any change invalidates it. Not authentication — only
integrity of the confirmation step. Replicas share `CHAT_STATE_SECRET`.

**ADR-F: Explicit confirmation is decided in code.** Even if the model calls `confirm_user_profile`, the server checks
the raw user message against a deterministic affirmation lexicon (no negations/corrections/digits); the UI button is
an unambiguous alternative.

**ADR-G: Grounding check on numbers.** Q&A answers must cite provided sources, and every number must appear in the
cited text; otherwise one escalation, then a deterministic quote of the sources. Cheap, catches the most harmful
errors (wrong percentages), does not claim full factual verification.

**ADR-H: Mock mode as a first-class, labeled adapter.** Everything can run without credentials (`make run-mock`);
every response/report carries `mode`, and mock never silently replaces live.

**ADR-K: Live by default for the reviewer, mock by default for code.** `.env.example` selects live mode with sensible
caps, standard deployment names and a verified API version, so a reviewer only adds two endpoints and two keys.
Settings classes still default to mock: tests, CI and a checkout without `.env` can never make a billed call.

**ADR-L: Assignment data and a prebuilt index are in the repository.** `phase1_data/`, `phase2_data/` (unchanged
assignment files) and `knowledge/index_live/` (ADA-002 vectors of the six HTML files, 2 MB) are committed. A fresh
clone answers questions without a build step or 22 embedding calls; `make verify-index` proves the index matches
the HTML files and `make index-live` rebuilds it. Ground-truth labels of the supplied examples stay local.

**ADR-M: "Valid 9-digit ID" means nine digits.** The assignment's wording and its own sample forms (which carry IDs
that are not valid Israeli IDs) call for accepting any 9 digits. The Israeli check digit is an opt-in
(`CHAT_STRICT_ID_CHECKSUM=true`). Consequence: an unlabelled 9-digit number can be the ID or the card. The check
digit is therefore used as *evidence* instead of a gate: of two bare numbers, the one that is a valid ID number is
the ID whatever the order. Without that evidence the asked order is used, the tool result makes the assistant read
the assignment back, and `swap_id_and_card_numbers` lets the user fix it with "it's the other way round". A single
bare number with both fields open is never guessed - the user is asked.

**ADR-N: High-resolution OCR on, with a fallback.** Measured at OCR level on 6 documents: with `ocrHighResolution`
every text value of the three supplied sample PDFs is readable (83/83 vs 79/83 - the four misses were phone numbers
whose first digit box was misread), no change on three JPG scans. It is an add-on billed per page, so it is a
setting (`AZURE_DOCUMENT_INTELLIGENCE_HIGH_RES`), and a resource that rejects it falls back to plain layout once.

**ADR-O: Repairs must be evidence-based and visible.** Two deterministic checks act on extraction output, both
generic and both reported: (1) a complete phone number that does not start with 0 gets its leading 0 restored
(`leading_zero_restored`; incomplete or foreign-looking numbers are left as read); (2) a personal-details value
mapped to a field although it is printed under another field's column header triggers one corrective model round
(`label_conflict`); if the model insists, the value is kept and flagged (`label_mismatch`); (3) one printed value
fills one table cell: an OCR reference returned in two single-cell table fields is removed from the field that is not
under its column header, and only if the header's own field already holds it (`duplicate_of_other_column`) - a
misplaced but not duplicated value is never removed. No value is ever invented, and the model still performs the
mapping.

**ADR-P: Category-complete retrieval.** Each plan has six services per category. After ranking, the remaining
services of the best hit's category (same HMO and tier only) are added, so broad questions get complete answers
and the top-K cut-off cannot hide a neighbouring service. Cost: about 800 more input tokens per question.

**ADR-I: Guard scopes.** Pattern checks run on everything the model reads; known-value checks only on request-specific
content (static prompts are code). Fixes false blocks for names that are also prompt words ("User").

**ADR-J: Single-instance live ledger.** A local file ledger caps billed calls in demos/evals; an organization-wide
budget would need shared atomic storage, intentionally out of scope.

## Deviations from the plan

- Presidio was not added: Hebrew support would require custom recognizers on top of an English-centric NER; the
  allowlist/denylist/cue approach is local, deterministic and tested. Documented as a residual-risk item.
- Docker is not installed on the development machine; Compose is verified in CI (build + health + smoke).
