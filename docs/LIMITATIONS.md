# Limitations and future work

## Live verification status (final, after the submission round of 2026-12-20)
- **Owner's manual test through the browser UI (2026-12-20):** 9 forms, 314/315 fields correct; the one error was
  a duplicated value (apartment number also returned as entrance) on a newly generated English form. In the chat the
  owner found three Q&A defects (an unsupported claim without sources, an error instead of a refusal on an
  instruction-override message, a Hebrew answer to an English question). The manual session did not record a result
  for every scenario of the testing kit, so no pass rate is claimed for it.
- **Live regression round after the fixes (30 model/embedding + 3 OCR calls, every case once):**
  - Extraction: 4 documents, 140/140 fields; the duplicate rule fired on the form that had the error. Five of the
    nine manually tested documents (the three assignment examples, the blank form, the sparse scan) were not re-run
    after the change. The rule cannot help when a value is misplaced without being duplicated, or when the printed
    column header is not recognised by OCR - those cases still rely on the corrective round and the warning.
  - Chat: 7 of 8 cases passed; the eighth stopped at the call cap and passed in the final verification.
- **Final verification (22 model/embedding calls, no OCR):** all 8 regression cases now have a live pass, and the
  three chat fixes were confirmed through the browser UI in Live mode in English and Hebrew. Every case ran once.
  - The model answered `not_found` by itself in all four unsupported-service cases. The path that rejects an
    unsupported `answer` (with or without figures) therefore ran live only for the Hebrew override request (the
    first reply was rejected, GPT-4o answered); for invented benefit claims it is covered by offline tests only.
  - The wrong-language corrective round and the fallback list never ran live (every language case passed at the
    first attempt).
  - The provider's content filter refused the English override request but not the Hebrew one; the Hebrew request
    was declined by the model. Filter behaviour belongs to the Azure resource and can differ per deployment; a
    filtered message during the collection phase was tested offline only.
  - A question about a service that is not in the knowledge base costs 4-6 calls (the model searches once or twice
    before it answers `not_found`).
  - Model wording is not checked: one Hebrew service name in a live answer had a spelling slip; figures and sources
    were correct.
- The Q&A acceptance check is structural (status, cited ids, numbers, language). A reply labelled `clarify` or
  `other`, or a cited sentence without numbers, is not checked for meaning.
- Language detection counts Hebrew and Latin words; a message with no majority uses the UI language. The
  knowledge base is Hebrew, so in an English conversation the fallback list has English service names but quotes the benefit terms
  in Hebrew (and says so).
- All evaluation work ran in owner-approved, capped rounds: 525 model/embedding calls and 25 OCR calls in total. The
  last round used 22 of 25 approved model calls and no OCR call. The owner's manual session added 108
  model/embedding calls and 11 OCR calls of their own.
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
  `collect_user_v6` and the swap tool were not part of any automated live run. The owner verified manually in live
  mode that the swap works; the check-digit assignment and the read-back have no recorded live result. Two made-up numbers that both fail (or both pass) the check digit still depend on the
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
  CI) an automated live smoke test through the browser UI (the owner's manual session above is the only live UI run,
  on the round-10 code; the final verification drove the chat page in Live mode with a headless browser. The
  extraction page was not run live through the browser after the duplicate rule - that fix was checked through
  the service code path).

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
