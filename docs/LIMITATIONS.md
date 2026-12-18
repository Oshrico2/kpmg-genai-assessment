# Limitations and future work

## Live verification status
- Done (owner-approved, capped): preflight, live ADA-002 index, live extraction eval on 12 documents with a
  mini/4o/smart comparison, live chat/RAG/QA eval, targeted re-run after fixes. See `docs/EVALUATION.md`.
- **Not re-measured live** (budget exhausted): the segment-evidence literal rule and the dense-form→4o routing policy
  added after the comparison; the live UI smoke test.
- **Retrieval threshold** (`RAG_THRESHOLD_LIVE=0.74`) is not calibrated: ADA-002 gives off-topic questions high
  similarity, so 2 of 3 off-topic probes still retrieved sources; the QA prompt and citation/number checks are the
  safeguard. A reranking step or calibrated threshold would need a larger labeled set.
- Small samples (12 forms, 4 conversations, 10 retrieval questions). Costs unknown (prices not verified).

## Known technical limitations
- **Masking is best-effort.** Names that are frequent words, indirect identifiers and OCR errors are residual risks
  (SECURITY.md). Q&A keeps short numbers (ages, counts) visible by design.
- **Mock mode** uses a PDF text-layer reader (Hebrew visual-order heuristics), a heuristic field mapper and lexical
  vectors; it is a demo/test adapter only. JPGs in mock mode work only for the committed synthetic fixtures (recorded
  replay).
- **Remaining live extraction errors:** address-row column confusion, occasionally missed accident description, and
  OCR misreads where a typed digit overlaps a pre-printed mark (flagged, never auto-corrected).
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
