# Limitations and future work

## Live verification status (final)
- Done (owner-approved, capped; 261 model/embedding + 16 OCR calls in total): preflight; live ADA-002 index; mini/4o/
  smart comparison; error attribution; RAG calibration; unseen hold-out; live UI smoke test; final 15-document
  extraction eval (0.912 exact on answerable); final chat eval (collection 0.963, hit@4 1.0, off-topic declined).
- **Not re-measured after the last fixes** (budget used): the date-hint fix and all-4o routing were verified on 2 of the
  3 supplied forms (29/30 each) — not on supplied ex3 or the 8 synthetic forms; the extraction tuning-set number
  (0.888) predates them.
- **Chat collection is not fully reliable:** the "invalid ID then corrected" English case passed once and failed once
  (corrected ID not stored). Likely cause: two 9-digit references in context; now metered (`invalid_value`) but not
  fixed. Mitigation in the product: the review step shows the missing field and the user can restate it.
- **Retrieval:** ADA-002 in-scope and off-topic similarity scores overlap (0.79–0.89 vs 0.70–0.84); the threshold
  (0.765) keeps all relevant answers, and off-topic questions are declined by the QA prompt + citation checks
  (verified live on one off-topic question per run, small sample). Hit@1 0.70 (the right record is in the top 4).
- **Remaining extraction errors:** OCR misreads of digits typed over a pre-printed mark (phones), occasional
  signature false fills, false fills of section-5 medical fields on one synthetic form, a few body-part/job-type errors.
- Small samples (15 forms, 5 live conversations per run, 34 retrieval questions); unseen forms use clean typed
  "handwriting". Temperature 0 does not make Azure outputs fully deterministic. Costs unknown (prices not verified).

## Known technical limitations
- **Masking is best-effort.** Names that are frequent words, indirect identifiers and OCR errors are residual risks
  (SECURITY.md). Q&A keeps short numbers (ages, counts) visible by design.
- **Mock mode** uses a PDF text-layer reader (Hebrew visual-order heuristics), a heuristic field mapper and lexical
  vectors; it is a demo/test adapter only. JPGs in mock mode work only for the committed synthetic fixtures (recorded
  replay).
- **Single-instance budget ledger** and local metrics files; no distributed rate limiting.
- **No authentication**; profile confirmation is not identity or entitlement proof. The browser holds the user's own
  data in memory only; refresh clears it.
- **Signature** is represented as the content on the signature line; no presence detection for drawn signatures
  (DI layout does not label signatures).
- The HTML knowledge base is assignment sample data, not current health-fund policy; answers are not medical advice.
- Docker Compose was not run on the development machine (Docker not installed); it is built and smoke-tested in CI.

## Realistic next steps
1. Run the approved live evals; calibrate the retrieval threshold and the extraction escalation signals on a
   development subset; keep a held-out set.
2. Add DI `ocrHighResolution`/key-value features only if evals show benefit (cost trade-off).
3. Optional local NER (e.g. a Hebrew-capable model) as an additional masking layer, measured against the same set.
4. Shared atomic budget (e.g. Azure-native quotas) and authenticated same-origin proxy before any remote hosting.
