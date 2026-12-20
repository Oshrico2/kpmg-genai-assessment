# Limitations and future work

## Live verification status (final, after the submission round of 2026-12-20)
- All live work ran in owner-approved, capped rounds: 473 model/embedding calls and 22 OCR calls in total. The last
  round used 48 of 50 approved model calls and 6 of 6 OCR calls.
- **Extraction:** one run of 15 documents with the final pipeline: 0.991 exact match on answerable fields
  (314/317), the three supplied sample forms 91/91. Ten field errors remain in that run:
  - 6 false fills on the synthetic fixtures (previous round: 8): five in the section-5 medical fields and one in the
    accident description, all on fields that are empty in the ground truth. The synthetic forms carry a "synthetic
    test document" footer without any field label, which is the only unlabelled text on those pages and the likely
    source (the returned values themselves are not stored, so this was not confirmed value by value). The new
    prompt rule against unlabelled margin text did not remove it. The supplied forms have no such footer and show no
    false fills; stray unlabelled text on a real scan could behave the same way.
  - 2 job-type errors caused by OCR misreading one synthetic Hebrew word (also with high-resolution OCR).
  - 2 errors on one hold-out scan (apartment number returned as entrance). The column-header check added afterwards
    fixed it in a re-run of that document (30/30), which is **not** part of the 15-document figure.
- **High-resolution OCR** was measured on 6 documents only (budget): clear gain on the three sample PDFs, no change
  on three JPG scans. The other 9 evaluation documents were scored with their cached standard reads. Latency and
  price of the add-on were not measured.
- **Chat collection** now defaults to GPT-4o. The head-to-head covered 3 unlabelled-answer scenarios, each once per
  model; both stored every field, mini needed a GPT-4o rescue round in 2 of 3. The full collection, context and
  manual suites were last run live on GPT-4o mini (rounds 6–8) and were **not** repeated on GPT-4o or with the
  9-digit ID rule; they pass in mock mode.
- **Unlabelled ID + card numbers.** With any 9 digits accepted as an ID, two bare 9-digit numbers are assigned by
  the ID check digit when exactly one of them is a valid ID number (always the case for a real ID next to a typical
  card number); otherwise by the order the assistant asked, and the assistant reads the assignment back. "It's the
  other way round" swaps them through a tool. All of this is verified offline (mock model, 16 tests); the new prompt
  `collect_user_v6` and the swap tool have **not** been exercised by the live model - no Azure calls were approved
  after they were written. Two made-up numbers that both fail (or both pass) the check digit still depend on the
  read-back and the review card.
- **Q&A:** broad-category and other-plan questions passed 4/4 (HE/EN, each once). 3 of those 4 first answers were
  rejected by the grounding check and answered by the escalation call; numbered lists were one cause (fixed), one of
  two re-checked questions still escalated. Answers were correct; the cost is one extra GPT-4o call.
  Off-topic questions were last verified live in rounds 3–4.
- **Retrieval:** ADA-002 in-scope and off-topic similarity scores overlap; the threshold (0.765) keeps all relevant
  answers and off-topic questions are declined by the QA step. Hit@1 0.70 before query expansion.
- Small samples throughout (15 forms, a few dozen conversations, 34 + 22 + 4 retrieval/Q&A questions); most cases
  ran once; unseen forms use clean typed "handwriting"; real handwritten forms were not tested. Temperature 0 does
  not make Azure outputs fully deterministic.
- Not run in this round: Docker Compose locally (no Docker on the development machine; built and smoke-tested in
  CI) and a live smoke test through the browser UI after the last changes (last one: round 3). The live code path
  was exercised through the service APIs by the eval runners.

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
1. Repeat every live suite several times on the final defaults for reliability statistics; test real handwritten
   forms and more unseen layouts; measure high-resolution OCR on all documents, including latency and price.
2. Give unlabelled page text (footers, stamps) its own segment kind so it can never be mapped to a field.
3. Optional local NER (e.g. a Hebrew-capable model) as an additional masking layer, measured against the same set.
4. Shared atomic budget (e.g. Azure-native quotas) and authenticated same-origin proxy before any remote hosting.
