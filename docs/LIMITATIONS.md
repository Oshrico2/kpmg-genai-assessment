# Limitations and future work

## Live verification status (final)
- Done (owner-approved, capped; 308 model/embedding + 16 OCR calls in total): preflight, live index, model
  comparison, error attribution, RAG calibration, unseen hold-out, live UI smoke test, final chat eval (round 4) and
  the **final 15-document extraction eval of the final implementation (0.956 exact on answerable)**, plus a ×3 live
  re-test of the ID-correction fix (corrected ID stored 3/3).
- **Chat collection is not fully reliable:** in 1 of 3 repeats the model omitted age/HMO/tier given in multi-field
  messages (the deterministic guard covers only 9-digit ID/card identifiers). It fails safe (no review until complete,
  the assistant asks again) but costs the user an extra turn. Not fixed (out of the ID-fix scope).
- The full chat suite (all 4 collection cases + retrieval + QA) was last run live in round 4, before the ID-correction
  guards; only the failing case was re-run after them, and with a guard version that still parsed the inline legend
  (fixed afterwards, regression-tested offline, not re-run live).
- **Retrieval:** ADA-002 in-scope and off-topic similarity scores overlap; the threshold (0.765) keeps all relevant
  answers and off-topic questions are declined by the QA step (verified live on one question per run). Hit@1 0.70.
- **Remaining extraction errors:** section-5 medical-field false fills on two synthetic forms, OCR digit misreads over
  pre-printed marks (phones), signature and entrance mapping errors, a few job-type/body-part errors.
- Small samples (15 forms, few live conversations, 34 retrieval questions); unseen forms use clean typed
  "handwriting"; temperature 0 does not make Azure outputs fully deterministic. Costs unknown (prices not verified).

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
