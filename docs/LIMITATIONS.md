# Limitations and future work

## Live verification status
- Done (owner-approved, capped): preflight; live ADA-002 index; extraction comparison mini/4o/smart on 12 docs;
  chat/RAG/QA eval; RAG threshold calibration (36 labeled queries); **unseen hold-out** extraction (3 forms, 68/68);
  **live UI smoke test** (chat collect→review→confirm→grounded answer, off-topic decline, extraction upload).
- **Not re-measured live:** the 12-document tuning set with prompt `extract_v2` + final routing (the run's results were
  lost to a report bug; ≈ 17–21 calls needed). Full 4-case collection suite after the inline-legend fix (only the
  two failing English cases and one UI conversation were re-run).
- **Retrieval:** ADA-002 in-scope and off-topic similarity scores overlap (0.79–0.89 vs 0.70–0.84), so the
  calibrated threshold (0.765) cannot reject all off-topic questions; the prompt and citation/number checks do that
  (verified live on one example). Hit@4 0.92 on the calibration set (2 misses).
- Small samples (15 forms, ~6 conversations, 34 retrieval questions). Unseen forms use clean typed "handwriting".
  Costs unknown (prices not verified).

## Known technical limitations
- **Masking is best-effort.** Names that are frequent words, indirect identifiers and OCR errors are residual risks
  (SECURITY.md). Q&A keeps short numbers (ages, counts) visible by design.
- **Mock mode** uses a PDF text-layer reader (Hebrew visual-order heuristics), a heuristic field mapper and lexical
  vectors; it is a demo/test adapter only. JPGs in mock mode work only for the committed synthetic fixtures (recorded
  replay).
- **Remaining live extraction errors (prompt v1 attribution):** mostly mapping errors in the address row and accident
  description (addressed by `near_labels` in v2, verified only on the unseen set); OCR misreads where a typed digit
  overlaps a pre-printed mark (flagged, never auto-corrected); occasional signature false fill.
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
