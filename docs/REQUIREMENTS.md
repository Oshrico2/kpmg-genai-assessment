# Requirements traceability

Source: original assignment `readme.md` (KPMG, `Home-Assignment-GenAI-KPMG`), plus approved project enhancements.
Status: **pass** (verified by a listed test/artifact) · **partial** · **pending** · **fail** · **pending-live** (implemented
and verified offline; real-Azure verification awaits the owner's bounded approval).

> Mock results are never counted as live model quality. "Evidence" lists the exact command or file.

## KPMG requirements

| ID | Requirement (README) | Implementation | Evidence | Status |
|---|---|---|---|---|
| G-01 | Four-day assessment | Milestone plan in `PROGRESS.md` | — | pending |
| G-02 | Native Azure OpenAI SDK only; no LangChain/frameworks | — | — | pending |
| G-03 | Use pre-deployed resources; credentials from email | — | — | pending |
| P1-01 | OCR via Azure Document Intelligence (layout) | — | — | pending |
| P1-02 | Azure OpenAI extracts fields → JSON | — | — | pending |
| P1-03 | UI to upload PDF/JPG and display JSON (Streamlit/Gradio) | — | — | pending |
| P1-04 | Forms filled in Hebrew or English | — | — | pending |
| P1-05 | Missing / unextractable fields → empty string | — | — | pending |
| P1-06 | Method to validate accuracy and completeness | — | — | pending |
| P1-07 | Exact output JSON format | — | — | pending |
| P2-01 | Stateless microservice using FastAPI/Flask | — | — | pending |
| P2-02 | Handle multiple concurrent users efficiently | — | — | pending |
| P2-03 | Session data and history managed client-side | — | — | pending |
| P2-04 | Frontend in Gradio/Streamlit | — | — | pending |
| P2-05 | Two phases: info collection and Q&A | — | — | pending |
| P2-06 | Azure OpenAI client library for Python | — | — | pending |
| P2-07 | Separate prompts for collection and Q&A | — | — | pending |
| P2-08 | Use provided `phase2_data` HTML files as KB | — | — | pending |
| P2-09 | Hebrew and English | — | — | pending |
| P2-10 | Comprehensive error handling and validation | — | — | pending |
| P2-11 | Logging of activities, errors, interactions | — | — | pending |
| P2-12 | First and last name | — | — | pending |
| P2-13 | ID number (valid 9 digits) | — | — | pending |
| P2-14 | Gender | — | — | pending |
| P2-15 | Age 0–120 | — | — | pending |
| P2-16 | HMO: Maccabi / Meuhedet / Clalit | — | — | pending |
| P2-17 | HMO card number (9 digits) | — | — | pending |
| P2-18 | Tier: Gold / Silver / Bronze | — | — | pending |
| P2-19 | Confirmation step to review and correct | — | — | pending |
| P2-20 | Collection managed by the LLM, no hardcoded Q&A / form | — | — | pending |
| P2-21 | Answers based on user's HMO and tier from KB | — | — | pending |
| P2-22 | All user info + history passed with each request | — | — | pending |
| S-01 | Source code via GitHub | Private repo `Oshrico2/kpmg-genai-assessment` | `gh repo view` → PRIVATE, owner Oshrico2 | partial |
| S-02 | Setup and run instructions | — | — | pending |

## Evaluation criteria → demo evidence

| # | Criterion | Evidence |
|---|---|---|
| 1 | Microservice Architecture | pending |
| 2 | Technical Proficiency | pending |
| 3 | Prompt Engineering & LLM Utilization | pending |
| 4 | Code Quality & Organization | pending |
| 5 | User Experience | pending |
| 6 | Performance & Scalability | pending |
| 7 | Documentation | pending |
| 8 | Innovation | pending |
| 9 | Logging & Monitoring | pending |

## Approved enhancements (not KPMG mandates)

| ID | Enhancement | Implementation | Evidence | Status |
|---|---|---|---|---|
| E-01 | Privacy by design (local masking, refs, egress guard) | — | — | pending |
| E-02 | AI Gateway (sole Azure OpenAI caller) | — | — | pending |
| E-03 | Smart model routing + bounded escalation | — | — | pending |
| E-04 | Token/usage/cost controls and live budget gate | — | — | pending |
| E-05 | Metadata-filtered semantic RAG (ADA 002 + NumPy) | — | — | pending |
| E-06 | Observability (structured logs, correlation IDs, metrics page) | — | — | pending |
| E-07 | Tests + native evals | — | — | pending |
| E-08 | Docker Compose + GitHub Actions CI | — | — | pending |
| E-09 | Unified bilingual UI (5 screens, RTL/LTR) | — | — | pending |
| E-10 | Full documentation set | — | — | pending |
