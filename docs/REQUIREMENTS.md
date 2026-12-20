# Requirements traceability

Source: original assignment `readme.md` (KPMG `Home-Assignment-GenAI-KPMG`, verified byte-identical to the supplied
ZIP) plus approved enhancements. Status: **pass** (verified by the listed test/artifact) · **pass-mock** (implemented
and verified offline; live behavior not yet measured) · **partial** · **pending-live** (needs owner budget approval).
Mock evidence is never counted as live model quality.

## KPMG requirements

| ID | Requirement | Implementation | Evidence | Status |
|---|---|---|---|---|
| G-01 | 4-day assessment, prioritized | milestones in `PROGRESS.md`; mandatory paths first | git history | pass |
| G-02 | Native Azure OpenAI SDK only; no LangChain/frameworks | `services/ai_gateway/app/providers/azure.py` (`AsyncAzureOpenAI`); `requirements/*.txt` | dependency list; `test_azure_adapter_builds_native_payload_and_parses_tool_calls`; live preflight | pass |
| G-03 | Use pre-deployed resources; credentials from email | `.env.example` (live by default; only two endpoints and two keys to fill), `scripts/azure_preflight.py` | config preflight OK; live preflight 4/4 (`docs/EVALUATION.md`) | pass |
| P1-01 | OCR with Azure Document Intelligence (layout) | `services/extraction/app/ocr/azure_di.py` (`prebuilt-layout`, async; `ocrHighResolution` add-on on by default with a plain-layout fallback) | `test_azure_di_normalize.py`; live preflight; live eval on 15 docs (PDF+JPG); OCR-level comparison on 6 docs (`ocr_highres_compare.json`) | pass |
| P1-02 | Azure OpenAI extracts fields → JSON | `extractor.py`, `prompts/extract_v3.md`, strict `json_schema` | final live eval (round 10, one run): exact on answerable 0.991 (314/317, 15 docs), the 3 supplied sample forms 91/91, unseen 0.985, false-fill 3.4% — `docs/EVALUATION.md` | pass (measured); owner's manual UI test: 9 forms, 314/315 fields; after the duplicate rule: 4 forms re-checked live, 140/140 |
| P1-03 | UI uploads PDF/JPG, displays JSON | `frontend/views/extraction.py` | `tests/e2e/test_extraction_browser.py` (PDF + JPG) | pass |
| P1-04 | Hebrew or English forms | bilingual prompt; values kept in original language | `syn_he_*`, `syn_en_full` PDF/JPG tests; live eval incl. English-filled PDF/JPG | pass |
| P1-05 | Missing/unextractable → "" | evidence check, `empty_no_evidence`, no defaults | `test_partial_form_leaves_missing_fields_empty`, blank form → 0 refs, false-fill metric | pass |
| P1-06 | Method to validate accuracy & completeness | runtime validation report + `evals/runners/extraction_eval.py` with ground truth; OCR-vs-LLM error attribution; unseen hold-out | `docs/EVALUATION.md`, `evals/reports/live_summary.json`; runtime repairs are flagged (`leading_zero_restored`, `label_mismatch`) | pass (method + live measurement) |
| P1-07 | Exact output JSON format | `shared/contracts/extraction.py` (strict, 35 leaves) | `test_canonical_schema_equals_readme_exactly_including_order` | pass |
| P2-01 | Stateless microservice (FastAPI) | `services/chat` | `test_stateless_across_instances_restart_or_replica`; E2E backend restart | pass |
| P2-02 | Many concurrent users efficiently | async I/O, pooled clients, semaphores | `test_parallel_users_are_isolated` (15 concurrent), E2E two browsers | pass |
| P2-03 | Session data & history client-side | JS component `frontend/components/chat_browser` | E2E: no web storage/cookies/URL, reload clears, rerun keeps | pass |
| P2-04 | Gradio/Streamlit frontend | Streamlit app, 5 views | E2E; live UI runs (`docs/screenshots/live_*.png`, last one after the final fixes) | pass |
| P2-05 | Collection and Q&A phases | `orchestrator.py` phases collect→review→qa | `test_english_collection_review_confirm_and_qa`, E2E | pass |
| P2-06 | Azure OpenAI Python client | Gateway adapter | live preflight | pass |
| P2-07 | Separate prompts for collection and Q&A | `collect_user_v6.md`, `qa_v4.md` | prompt versions in requests/reports | pass |
| P2-08 | Use the phase2_data HTML files as KB | `knowledge/parser.py` (324 benefit records) | `test_real_kb_facts` (realdata), `test_synthetic_kb_structure` | pass |
| P2-09 | Hebrew and English | bilingual UI/prompts/errors; RTL/LTR | HE/EN tests and E2E | pass |
| P2-10 | Error handling & validation | typed error taxonomy, strict schemas, limits; provider content-filter rejections become a polite refusal | `test_strict_request_validation`, gateway error tests, `test_filtered_question_gets_a_polite_refusal_and_leaves_the_state_untouched` | pass (refusal path verified live, incl. through the browser UI) |
| P2-11 | Logging of activities/errors/interactions | allowlisted JSON logs + metrics | `test_log_formatter_*`, `test_reply_and_metrics_contain_no_raw_values` | pass |
| P2-12 | First & last name | `profile.check_name`, refs (one per word); full-name answers split into first + last | HE/EN multi-word tests; `test_chat_live_transcript.py`; live round 8: transcript replay + name scenarios pass (0 duplicated names) | pass (live, single run + re-test ×3) |
| P2-13 | ID: valid 9 digits | exactly 9 digits, leading zeros kept; optional Israeli check digit (`CHAT_STRICT_ID_CHECKSUM=true`); stale-reference rule + post-turn validation guard for corrections | `test_field_checks`, `test_strict_mode_enforces_the_israeli_check_digit`, `test_any_nine_digit_id_is_accepted_by_default`, `test_chat_id_correction.py`; live ×3 (strict rule, round 5): corrected ID stored 3/3; live round 10 (9-digit rule): unlabelled ID + card stored 3/3 | pass |
| P2-14 | Gender | explicit only (never inferred) | prompt rule; field tests | pass |
| P2-15 | Age 0–120 | strict int, 0 vs missing; bare ages recognized from HE/EN question forms and as the only 1–3 digit field | boundary tests; `age_zero_boundary` eval; `test_chat_manual_round8.py` | pass (round-8 live: bare ages 2/2) |
| P2-16 | HMO Maccabi/Meuhedet/Clalit | enum + HE/EN synonyms; others rejected | `test_field_checks` | pass |
| P2-17 | HMO card 9 digits | string, leading zeros | tests; E2E review shows `012345678` | pass |
| P2-18 | Tier Gold/Silver/Bronze | enum + synonyms | tests | pass |
| P2-19 | Review, correction, confirmation | `request_confirmation`, revision invalidation, button/affirmation gate, HMAC token; partial updates preserve validated fields; refreshed review after a correction | `test_correction_after_review_*`, `test_llm_confirmation_requires_explicit_user_approval`, `test_chat_context.py` (8 fields × HE/EN), `test_chat_manual_round8.py` (each single correction updates the rendered profile, 8 fields × HE/EN), E2E one-by-one card corrections; live round 7: corrections 16/16, reverts 2/2 | pass (live, single run) |
| P2-20 | LLM-managed collection, no hardcoded Q&A/form | native tools; read-only review card only; code-side validation guards incl. bare answers mapped by the assistant's pending question (model still performs every update) | final live suite: 27/27 fields, 4/4 reviews, 3 guard recoveries; `test_chat_multifield.py`, `test_chat_context.py` | pass (live, small sample); bare answers live 5/7 (round 7) → round 8 live: bare ages + both bare ID/card cases pass, small talk answered |
| P2-21 | Answers by user's HMO & tier from KB | deterministic filter + cosine + category completion + citations + number check | live: hit@4 1.0, 0 wrong-HMO/tier results, grounded HE/EN answers with 80%; follow-up / ambiguous questions via context-aware rewriting + KB-grounded expansion (live ADA: expected record first in 18/18, legacy 11/18 in sources; 0 wrong-scope; `test_chat_followup.py`); index/gateway mode mismatch refused before any billed embedding (`INDEX_MODE_MISMATCH`, `/ready` degraded), `make verify-index` ; round 10 live: broad-category and other-plan questions 4/4 (HE/EN, `qa_plan_eval`); after the owner's manual test: a benefit answer must cite a retrieved source, "not found" is worded by the application, answer language follows the question (`test_chat_manual_round11.py`, prompt `qa_v4`) | pass (live, small sample); `qa_v4` checks: live regression 8/8 cases (HE/EN, each once) and a live run through the browser UI |
| P2-22 | All info + history passed each request | `ChatRequest.state` envelope | API contract + restart tests | pass |
| S-01 | Source code via GitHub | repo `Oshrico2/kpmg-genai-assessment`, including the assignment data folders and a prebuilt index | CI runs | pass |
| S-02 | Setup and run instructions | `README.md`, `.env.example`, `Makefile`, Compose | fresh-clone verification (clone → `make install` → `make check` → mock and live start-up, `docs/EVALUATION.md`); CI docker smoke | pass |

## Evaluation criteria → evidence

| # | Criterion | Evidence |
|---|---|---|
| 1 | Microservice architecture | 3 FastAPI services + UI, separate Dockerfiles/health, internal-only Gateway; `docs/ARCHITECTURE.md`; restart/replica tests |
| 2 | Technical proficiency (Azure OpenAI, data processing) | native SDKs, structured outputs, tools, embeddings, DI layout normalization, HTML table parsing; live preflight |
| 3 | Prompt engineering & LLM use | 3 versioned prompts, reference legend, tool design, routing/escalation, grounding check (`docs/AI_DESIGN.md`) |
| 4 | Code quality & organization | typed contracts, ruff lint+format, 409 tests + 8 E2E, CI |
| 5 | User experience | bilingual RTL/LTR UI, review card, source chips, typed localized errors, E2E |
| 6 | Performance & scalability | async, bounded concurrency, stateless replicas, 15-user parallel test, p50/p95 metrics |
| 7 | Documentation | README + 10 docs incl. traceability, ADRs, demo guide |
| 8 | Innovation | privacy-preserving reference routing for OCR + chat, double egress guard, evidence-checked restoration, HMAC-bound confirmation |
| 9 | Logging & monitoring | allowlisted JSON logs, correlation IDs, metrics endpoints, Observability/Evaluation pages verified on final live data, `scripts/check_sanitized.py` in CI |

## Approved enhancements (not KPMG mandates)

| ID | Enhancement | Implementation | Evidence | Status |
|---|---|---|---|---|
| E-01 | Privacy by design | `shared/privacy/*`, sanitizer, refs, guard | privacy tests, canary eval (0 leaks) | pass-mock |
| E-02 | AI Gateway | `services/ai_gateway` | gateway API tests | pass |
| E-03 | Smart routing + bounded escalation | `router.py`, extractor/orchestrator signals | live measurements → extraction on GPT-4o; collection on GPT-4o (round 10 head-to-head: mini needed a GPT-4o rescue round in 2 of 3 cases); Q&A on mini with a grounding escalation | pass |
| E-04 | Token/usage/cost controls | ledger, caps, usage, unknown-cost handling | budget/retry tests | pass |
| E-05 | Metadata-filtered semantic RAG | `knowledge/`, `services/chat/app/rag.py` | live index + retrieval eval + threshold calibration (`rag_calibration_live.json`) | pass (score overlap documented) |
| E-06 | Observability | logs, metrics, dashboard | tests + page | pass |
| E-07 | Tests + native evals | `tests/`, `evals/` | CI | pass |
| E-08 | Docker Compose + CI | `docker-compose.yml`, `.github/workflows/ci.yml` | CI: lint-test ✅ e2e ✅ docker ✅ | pass |
| E-09 | Unified bilingual UI | `frontend/` | E2E | pass |
| E-10 | Full documentation | `docs/` | — | pass |
