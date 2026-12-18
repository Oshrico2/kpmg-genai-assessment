# Evaluation

> Every number below states its mode. **Mock** runs (offline adapters: PDF text layer / recorded OCR replay,
> heuristic mapper or deterministic mock LLM, lexical vectors) validate the *method* and the *protocol* — not model
> quality. **Live** runs used the pre-provisioned Azure resources within owner-approved, capped budgets on synthetic
> documents and the supplied assignment examples only. Small samples: read them as evidence of behavior, not as
> statistically robust accuracy.

## How to reproduce

```bash
make evals                                   # offline evals -> evals/reports/*.json|.md (+ private/)
# live (billed, approval required; Gateway running in live mode, e.g. on :8013):
GATEWAY_URL=http://127.0.0.1:8013 python -m evals.runners.extraction_eval --live --confirm-live --private \
    --strategy smart|mini_only|full_only --max-ocr 14      # OCR cached per document in evals/private/ocr_cache
GATEWAY_URL=http://127.0.0.1:8013 python -m evals.runners.chat_eval --live --confirm-live --real-kb \
    --index-dir knowledge/index_live
```

Persisted reports contain metrics, case ids, field paths and reason codes only — never extracted values or message
text. `evals/reports/live_summary.json` (committed) holds the live aggregates; full live reports stay local.

## Part 1 — accuracy and completeness method

**Ground truth** (independent of model output):
- 4 synthetic documents from `evals/fixtures/make_synthetic_forms.py` (own simplified layout, fake identities):
  Hebrew complete, English-filled, partial, invalid values — each as PDF **and** JPG → 8 cases (committed).
- 3 supplied filled examples + the blank form, labeled by manual visual inspection (git-ignored, `evals/private/`).
  Notes: ex1/ex3 IDs are written with 10 digits and kept verbatim; ex3 ticks "member of a health fund" without a
  fund → `healthFundMember=""`.

**Metrics** over all 35 leaves (normalization: NFKC, trim, collapse whitespace, strip trailing `.`/`,`):

| Metric | Definition | Why |
|---|---|---|
| exact match on answerable | correct / ground-truth non-empty leaves | blank fields cannot inflate it |
| precision of non-empty | correct / predicted non-empty | trustworthiness of produced values |
| recall / **completeness** | correct / ground-truth non-empty | observable fields captured (not "all fields filled") |
| **false-fill rate** | predicted non-empty where ground truth is empty / blank leaves | hallucination on blank fields |

**Runtime checks** on every request (no ground truth needed): schema validity, evidence traceability of every value
to this request's OCR references, rejected values, format warnings (ID length/checksum, calendar dates, date order,
phone/postal/time formats), OCR confidence. Signals, not an accuracy score.

### Live results — extraction (Azure DI `prebuilt-layout` + Azure OpenAI, API 2024-10-21)

Same documents and the same cached OCR for all strategies (OCR billed once: 12 calls).

| Strategy | Docs | Exact on answerable | Precision | False-fill | Chat calls | p50 / p95 latency |
|---|---|---|---|---|---|---|
| mini_only | 8 synthetic | 0.772 | 0.792 | 9.8% | (12 for all docs) | 4.2 / 5.0 s |
| full_only (GPT-4o) | 8 synthetic | **0.892** | **0.892** | 6.6% | (12) | **3.4 / 4.0 s** |
| smart (mini → one 4o escalation) | 8 synthetic | 0.867 | 0.867 | **5.7%** | (24) | 7.7 / 10.0 s |
| mini_only | all 12 | 0.727 (181/249) | 0.757 | 9.4% | 12 | 4.2 / 5.0 s |
| full_only | all 12 | 0.835 | 0.842 | 7.0% | 12 | 3.4 / 4.0 s |
| smart | all 12 | **0.847** | **0.847** | **6.4%** | 24 | 7.7 / 10.0 s |

Blank form: all 35 fields empty in every strategy (after the fixes below). Partial and invalid forms: perfect with
GPT-4o and with smart routing; invalid values were kept verbatim with warnings.

**First live run vs. after fixes (same OCR, smart):** exact on answerable **0.46 → 0.85**, false-fill **11.7% → 6.4%**.
Root causes found only with real DI output and fixed deterministically (all unit-tested):
1. DI returns a digit-box date as one 8-digit word (`25012023`) → now split into DD / MM / YYYY references.
2. DI uses Hebrew gershayim/geresh (`ס״ב`, `מס׳`) and splits `ת. ז.` → label normalization; single letters and
   short tokens at pre-printed positions (a caret-"0" read as `ח`, the signature `✗`) are treated as printed text.
3. Label vocabulary extended with DI's reading of the *blank* form; digit-only word groups in a segment are joined.
4. Attempt selection no longer favors the attempt that filled more fields (that rewards false fills).

**Changes made after the comparison (not re-measured live — budget exhausted):**
- Literal words inside a value are accepted only if they are visible in the same OCR segment as the value's references;
  copied label text before/after the value is trimmed with a warning. (Mini's most frequent rejections were exactly
  these: `jobType` with "כאשר עבדתי ב", descriptions containing connector words that are also label words.)
- **Routing policy from the data:** dense filled forms (> 15 value segments) start on GPT-4o; sparse forms start on
  mini; escalation only from mini. Rationale: smart cost ≈ mini + 4o for ≈ 4o quality on dense forms.

**Remaining error classes (live):** address-row column confusion (street / house number / entrance / apartment / city)
on some forms; accident description sometimes missed; phone numbers where the typed first digit overlaps a
pre-printed caret-0 are misread by OCR as 6/8 (flagged `mobile_format_unexpected`, never "corrected").

### Mock results — extraction (regression baseline only)

| Run | Docs | Exact on answerable | Precision | False-fill |
|---|---|---|---|---|
| `extraction_mock_smart.json` (text-layer OCR + heuristic mapper) | 8 synthetic | 0.848 | 0.918 | 1.6% |

## Part 2 — collection, retrieval, Q&A, privacy

| Suite | Measures |
|---|---|
| collection | 4 conversations (EN 3 turns, HE out-of-order, EN invalid→fixed, age 0): profile field accuracy, review reached, and an ambiguous "hmm ok maybe" must **not** confirm |
| retrieval | 10 HE/EN questions with expected record ids from the source tables: hit@1, hit@4, results outside the user's HMO/tier (must be 0), off-topic questions |
| qa | confirm a profile; grounded answers: citations in scope, expected number present (Maccabi Gold fillings 80%, HE + EN) |
| privacy | sanitizer span recall on 10 hand-labeled HE/EN messages (28 spans); canary leakage in captured provider payloads (mock) |

### Live results — chat (GPT-4o mini, ADA-002 live index of 348 records)

| Metric | Result |
|---|---|
| Collection (first run): field accuracy / review reached | 0.63 / 2 of 4 — HE out-of-order 8/8 ✅, age-0 3/3 ✅, both EN cases failed |
| Root cause | mini sometimes put the 2-digit (age) reference into `idNumber` and skipped the age |
| Fix | per-message inline legend (`[[D3]]=2 digits`), value-free "wrong reference" hints in tool results, prompt rule to map every value, escalation on objective reference errors |
| Collection (targeted live re-run of the two EN cases) | **8/8 and 8/8, review reached, mini only (no escalation)** |
| Explicit confirmation enforced (ambiguous reply never confirms) | ✅ all cases |
| Retrieval hit@1 / hit@4 | 0.70 / **1.00** (wrong-rank cases still retrieved the right record in the top 4) |
| Results outside the user's HMO/tier | **0** |
| In-scope top cosine scores | 0.771 – 0.902 |
| Off-topic questions with no evidence at threshold 0.74 | 1 of 3 — ADA-002's high baseline similarity; the QA prompt + citation/number checks are the safeguard, threshold calibration pending |
| Q&A grounded answers (HE + EN fillings question) | ✅ cited the correct in-scope record, contained 80% |

The live chat eval did not capture provider payloads (privacy canary checks run in the mock suites, where the exact
payload is captured: 0 leaks across 54 calls; sanitizer span recall 1.0 on the small labeled set).

### Mock results — chat

| Metric | synthetic KB | supplied KB (local) |
|---|---|---|
| collection field accuracy / review reached / explicit confirmation | 1.0 / 1.0 / yes | 1.0 / 1.0 / yes |
| retrieval hit@1 / hit@4 (lexical mock vectors) | n/a | 1.0 / 1.0 |
| results outside user's HMO/tier | — | 0 |
| canary leaks in provider payloads | 0 | 0 |

## Software tests

`make check`: 133 offline unit/integration tests. `make e2e`: 5 Playwright browser tests (two isolated users, rerun
stability, correction/confirm, backend restart mid-conversation, reload clears, HTML escaping, PDF/JPG upload).
CI runs both plus a Docker Compose build and smoke test.

## Live usage ledger (owner-approved)

| Scope | Calls | Notes |
|---|---|---|
| Preflight | 4 (cap 5) | mini tool call, 4o json_schema, ADA-002 1536-d, DI layout — all OK |
| Live KB index | 22 embedding calls | 46,434 tokens; reused afterwards (fingerprint `1c839df0f53a3279`) |
| Extraction evals (3 strategies + 1 diagnostic re-run) | 72 chat calls, 12 OCR calls | OCR cached across strategies |
| Chat evals + smoke + targeted re-run | 69 | — |
| **Total stage A+B** | **163 of 164** LLM/embedding, **12 of 14** OCR | live UI smoke test not run (budget used) |

Costs: unit prices for this resource/region were not verified → reported as **unknown** (never as 0).
