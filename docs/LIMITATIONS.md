# Limitations and future work

## Live verification status (final)
- Done (owner-approved, capped; 308 model/embedding + 16 OCR calls in total): preflight, live index, model
  comparison, error attribution, RAG calibration, unseen hold-out, live UI smoke test, final chat eval (round 4) and
  the **final 15-document extraction eval of the final implementation (0.956 exact on answerable)**, plus a ×3 live
  re-test of the ID-correction fix (corrected ID stored 3/3).
- **Chat collection:** the final full live suite reached 27/27 fields and 4/4 reviews; the validation guard recovered
  dropped values 3×. Each case ran once (small sample). Names are not covered by the guard (masked words have no
  reliable label); a dropped name is recovered by the assistant asking again. A model that ignores the guard note fails
  safe (incomplete profile, no review), at the cost of an extra user turn.
- **Conversation context (round 7):** live 23/25 (single run): review corrections 16/16 (all 8 fields, HE/EN), reverts
  2/2, bare answers 5/7 — mini ignored the code note on two bare ID+card answers. Follow-up fixes (asked order in the
  inline note, order-mismatch rejection, guard round on GPT-4o) are mock-verified only; live re-test needs approval. The pending-question
  detector is keyword based (HE/EN field names in the assistant's last question); unusual phrasings fall back to the
  model. A user who wants an older value back must restate it (old references cannot overwrite a valid field).
  Prompt v2 is longer (mock input tokens +28% per collection call).
- The off-topic Q&A check was not executed in the final run (budget cap); it was verified live in rounds 3 and 4.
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
