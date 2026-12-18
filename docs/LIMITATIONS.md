# Limitations and future work

## Pending live verification (requires separate owner approval)
- Live end-to-end extraction quality on real Document Intelligence output (only the preflight DI call was made, on a
  synthetic form). The DI → normalized layout → safe document path is unit-tested with synthetic layouts and the
  SDK models, but real scans may merge label/value lines differently than the PDF text layer.
- Live KB index (ADA-002) and calibration of the live retrieval threshold (`RAG_THRESHOLD_LIVE=0.74` is a starting
  point, not calibrated).
- Live conversational quality of `collect_user_v1` / `qa_v1` and the Mini vs 4o vs smart routing comparison.
- Costs: unit prices not verified for this resource/region → reported as unknown.

## Known technical limitations
- **Masking is best-effort.** Names that are frequent words, indirect identifiers and OCR errors are residual risks
  (SECURITY.md). Q&A keeps short numbers (ages, counts) visible by design.
- **Mock mode** uses a PDF text-layer reader (Hebrew visual-order heuristics), a heuristic field mapper and lexical
  vectors; it is a demo/test adapter only. JPGs in mock mode work only for the committed synthetic fixtures (recorded
  replay).
- **Small evaluation sets** (8 synthetic + 4 supplied forms; 10 retrieval questions): behavior evidence, not
  statistically robust accuracy.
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
