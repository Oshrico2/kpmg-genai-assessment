# PROGRESS

Status legend: ✅ done & verified · 🟡 partial · ⏳ pending · ⛔ needs owner approval

## Milestones
| Milestone | Status | Evidence |
|---|---|---|
| M0 setup & risk reduction | ✅ | private repo (Oshrico2), strict .gitignore, browser-memory PoC E2E incl. backend restart |
| Part 1 extraction | ✅ offline + live measured | final live exact-on-answerable 0.991 (15 docs, one run); the 3 supplied sample forms 91/91 |
| Part 2 collection + review/confirm | ✅ offline + live | live HE 8/8, EN 8/8 after fix; explicit confirmation enforced |
| Part 2 Q&A + RAG | ✅ offline + live index | live hit@4 1.0, 0 wrong-scope results, grounded answers |
| Gateway, routing, budget, observability | ✅ | unit/integration tests, metrics pages |
| Docs, CI, Compose | ✅ written; CI see below | docs/, .github/workflows/ci.yml |

## Live Azure (owner-approved scopes only)
- 2026-12-18: bounded preflight approved (≤5 calls) → **4 calls, 4/4 OK**: mini tool call, 4o json_schema, ADA-002
  1536-d, DI prebuilt-layout on a synthetic form. API version 2024-10-21. Cost: unknown (prices not verified).
- 2026-12-18: Stage A+B approved (≤164 LLM/embedding, ≤14 OCR) → used 163 + 12 OCR: live index, extraction evals
  (smart/mini_only/full_only), chat eval, targeted re-runs. Live UI smoke not run (budget used).
- Live findings drove fixes: DI date/geresh/pre-printed-mark handling (0.46 → 0.85), inline reference legend for
  collection (EN 2/8 → 8/8), measured routing policy (dense forms → 4o).

## Commands
`make run` (live from `.env`) · `make run-mock` · `make check` · `make e2e` · `make evals` · `make preflight` ·
`make verify-index` · `python scripts/secret_scan.py --all`

## Assignment source
ZIP `Home-Assignment-GenAI-KPMG-caf77ef…zip` (project root, git-ignored); readme + 4 PDFs + 6 HTML byte-verified.
Since 2026-12-20 the 4 PDFs and 6 HTML files are committed unchanged in `phase1_data/` / `phase2_data/` (owner decision).

## Decisions / changes vs plan
- Presidio not used (Hebrew support); allowlist/denylist/cue masking instead (DECISIONS ADR-B).
- Blank-form label vocabulary committed (ADR-D) — owner may veto.
- Docker not installed locally → Compose verified in CI only.

- 2026-12-18 round 3 (approved 40 calls): used 34 model/embedding + 4 OCR. RAG calibration (threshold 0.765), unseen
  hold-out extraction 68/68, live UI smoke test (chat + off-topic decline + extraction upload). A final 15-doc run's
  21 calls were lost to a report bug (fixed; per-case checkpoints added) → 12-doc tuning set with prompt v2 not
  re-measured (needs ≈ 17–21 calls, approval required).
- Error attribution (prompt v1 run): 6 OCR / 32 mapping / 11 false-fill errors → `near_labels` layout hints (prompt v2).

- 2026-12-18 round 4 (approved 60 calls, all used, 0 OCR): eval scripts dry-run on the live code path first,
  per-case checkpoints. Final extraction 0.912 exact on answerable (15 docs; unseen 68/68; false-fill 3.8%);
  date-hint fix verified on ex1/ex2 (23→29/30 each); routing → all extraction on GPT-4o (mini escalated 6/6).
  Final chat: collection 0.963, review 3/4, hit@4 1.0, 0 wrong-scope, off-topic declined.

- 2026-12-18 round 5 (approved 50, used 47, 0 OCR): ID-correction fix (stale-reference rule + post-turn validation
  guard, regression tests with mutation check); final 15-doc extraction 0.956 (unseen 0.985, false-fill 4.3%, all
  GPT-4o single call); ID re-test ×3: corrected ID stored 3/3 (1 run had an unrelated multi-field omission);
  dashboards verified on final live metrics; sanitization check added to CI.

- 2026-12-18 round 6 (approved 40, used 40): multi-field validation guard (all explicit fields; negation/conflict
  aware; regression + mutation tests). Full live chat suite: 27/27 fields, 4/4 reviews, 3 guard recoveries,
  hit@4 1.0, 0 wrong-scope, grounded QA; off-topic QA not executed (budget). Dashboards updated on final live data.

- 2026-12-19 round 7 (no live calls): manual-testing findings fixed — field preservation (stale references `kept`),
  pending-question mapping of bare answers, digit-group / prefix-hyphen / name-cue masking fixes, internal-hint
  cleanup ("0 digits"), mid-turn re-masking (mock PRIVACY_BLOCKED), refreshed review after corrections, prompt
  `collect_user_v2`, mock provider aligned. Context scenarios 25/25 (mock); mutation check 9/9. Live (approved 90; 77 calls + 12 rate-limit
  retries counted): 23/25 — corrections 16/16, reverts 2/2, bare answers 5/7, 0 reverted fields, 0 jargon.
  Follow-up for the 2 bare ID+card failures (order note, order-mismatch rejection, guard round on GPT-4o): mock-
  verified, live re-test pending approval.

- 2026-12-19 round 8 (owner's manual live testing; then approved 60 live calls, used 51): (1) the user's ID was restored into the card
  digit-count rule — the assistant's own "9 digits" was masked into references and the model copied the ID reference;
  rule phrases now stay literal in assistant history and restoration never prints an identifier as a count;
  (2) bare ages missed — "מה גילך" / "כמה אתה בן" / request sentences / "גילי" now recognized, bare small number = age
  when it is the only open 1–3 digit field; (3) code-computed "still missing" note + prompt `collect_user_v3`→`v4`;
  (4) single corrections verified to update the rendered review card (8 fields × HE/EN + browser E2E);
  (5) Q&A "index missing" = mock index loaded next to a live Gateway (Chat started before `KNOWLEDGE_INDEX_DIR` was
  set) — now `INDEX_MODE_MISMATCH` before the billed embedding, `/ready` degraded, index dir follows `AI_MODE`,
  `make verify-index` (live index verified offline: 348 records, ada-002, sources/parser/fingerprint current).
  254 tests + 6 E2E pass; mock context 25/25; mutation check: 29 new tests fail on the previous code.
  Owner's live transcript on v3 then showed first = last = full name and an ignored bare ID: the validation guard
  mapped a full-name answer to firstName and proposed the (single-reference) stored name as lastName. Fixed: one
  reference per word of a known name, full-name → first + last mapping, restated names excluded, ambiguous bare
  9-digit flagged (store from context or ask); prompt `collect_user_v4` (small talk, grouped questions, natural
  acknowledgements); greeting words ("מה שלומך") were masked into references - now allowlisted.
  Live (approved 60, used 51): new `--suite manual` replay 11/12 → guard now judges against the start-of-turn
  profile (model had stored both names as the last name) → re-test 3/3; transcript replay, names, card-rule PII,
  bare ages, round-7 bare ID+card cases, corrections, small talk all pass live; 0 duplicated names, 0 reverted
  fields, 0 jargon, 0 identity values in 51 outgoing requests; narration heuristic 3/16 replies.

- 2026-12-19 round 9 (no live calls): manual RAG test — Maccabi silver "ומה לגבי טיפולי שורש?" → "not available"
  (explicit question correct). Session metrics: 4 sources above threshold every turn → the record was not in the
  top-4. Root cause: short questions were embedded together with the previous question. Fix: context-aware query
  rewriting (standalone lead-stripped query + contextual query for follow-ups, one embedding request, primary hits
  first, off-topic follow-ups never get the previous topic), prompt `qa_v2`. New HE/EN follow-up/ambiguous eval
  (14 cases) 14/14 mock on both KBs; ablation rank 4 → 1; HMO/tier filter and out-of-scope safeguards unchanged
  (0 wrong-scope, OOS 1.0). Mutation check: legacy query fails 3 integration tests.
  Live (approved 85, used 82): 22-case suite 12/22 — English fine, Hebrew root-canal cases failed (rank 13–30 for
  EVERY Hebrew phrasing, old or rewritten). One batched diagnostic request: ADA-002 embeds short Hebrew service names
  poorly; with the KB's bilingual label rank 1. Fix: KB-grounded query expansion. Live re-test: expected record first
  in 18/18 (legacy 11/18 in sources, MRR 0.509 → 1.0), 0 wrong-scope; answers 7/10 on the re-tested cases (every
  root-canal case cites it with the 40%); misses: other-plan questions declined without restating the user's plan,
  "what does it include" without the percentage. ≈ 1,916 in / 43 out tokens per answered question.

- 2026-12-20 round 10, submission preparation (approved 50 model calls + 6 OCR calls; used 48 + 6):
  (1) fresh-clone setup: assignment data folders and a prebuilt ADA-002 index committed, `.env.example` live by
  default with standard deployment names and caps (reviewer fills two endpoints + two keys), `make run` checks the
  configuration, `make run-mock` needs no `.env`, UI opens in English;
  (2) chat: any 9-digit ID accepted (`CHAT_STRICT_ID_CHECKSUM` opt-in), collection on GPT-4o after a live
  head-to-head (both 3/3; mini needed a GPT-4o rescue round in 2 of 3 and 9 calls vs 6), category-complete
  retrieval + `qa_v3` (broad and other-plan questions 4/4 live, HE/EN), grounding check ignores list ordinals;
  (3) extraction: `ocrHighResolution` on by default after an OCR-level comparison (sample PDFs 83/83 readable vs
  79/83; JPG scans unchanged), phone leading-zero repair, glued-label fix ("חתימהX"), inline row labels, value-run
  joining under one column header, initials kept, `extract_v3`, column-header consistency check with one
  corrective round. Live: 15 documents 0.956 → **0.991** (314/317; errors 23 → 10), the 3 supplied sample forms
  85/91 → **91/91**; the one document with a new error re-run after the header check: 30/30.
  349 tests + 7 E2E pass; fresh-clone run (mock + live start-up) and a secret scan over the full Git history are clean;
  the Evaluation Report page crash on context/manual/follow-up reports is fixed (page-render tests added).
  Not repeated live: the full chat suites on the new defaults; UI smoke test; Docker locally. Screenshots are older.

- 2026-12-20 after round 10 (no Azure calls): unlabelled ID + card numbers are assigned by the ID check digit when
  it gives evidence, otherwise by the asked order with a read-back, and `swap_id_and_card_numbers` fixes "the other
  way round" (prompt `collect_user_v6`; mock-verified, not live-verified); Evaluation page fixes; new screenshots
  (English UI in mock mode, dashboards with the final live figures); CI verifies Compose in the mock and in the
  live configuration; `scripts/compare_extraction.py`. 365 tests + 7 E2E.

- 2026-12-20 owner's manual live test (108 model/embedding + 11 OCR calls by the owner): extraction 9 forms through
  the UI: 314/315 fields (1 false fill: apartment number duplicated into entrance on a new English form). Chat
  findings: unsupported benefit claim without sources, error instead of a refusal on an instruction-override
  message, Hebrew answer to an English question, wording, untranslated privacy notice. ID/card swap confirmed
  working in live mode by the owner.
- 2026-12-20 round 11, fixes + bounded live regression (approved 30 model/embedding + 3 OCR; used 30 + 3):
  chat: reply `status` and source-required answers, app-worded "not found", `CONTENT_FILTERED` -> polite refusal with
  unchanged state, answer language derived from the question and checked, prompt `qa_v4`, privacy notice inside the
  chat component; extraction: one printed table value fills one cell (`duplicate_of_other_column`).
  Live: extraction 4 documents 140/140 (rule fired on the failing form); chat 7 of 7 completed cases pass, 1 case
  (HE unsupported + figures) not completed at the call cap. 407 tests + 8 E2E. Screenshots retaken.

- 2026-12-20 round 12, final verification (approved 25 model/embedding calls, used 22, 0 OCR): the uncompleted
  Hebrew case passes (8/8 regression cases, each once); the three chat fixes confirmed through the browser UI in Live
  mode (EN + HE; flu vaccine -> "not found", override -> polite refusal, dental list in the question's language,
  next turn after a refusal answered normally). `escalation_reason` only when a second model call was made;
  English service names on source chips and in the fallback list. 409 tests + 8 E2E.

## CI
See the latest run on `main` in GitHub Actions (lint-test, e2e, docker).

## Next (needs a new approval)
Repeat the regression cases for reliability (about 30 calls); re-run the remaining
five manually tested forms after the duplicate rule (5 model calls, 2 OCR); repeat the collection, manual, context and follow-up suites on the final defaults (GPT-4o collection, 9-digit ID
rule) for reliability statistics; measure high-resolution OCR on all 15 documents incl. latency; find why some
grounded Q&A answers still need the escalation call; live smoke test through the browser UI.
