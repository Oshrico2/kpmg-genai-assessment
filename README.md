# KPMG GenAI Developer Assessment

Two Azure-backed capabilities in one Python monorepo:

1. **Form 283 field extraction** — Azure Document Intelligence (layout) → privacy masking → Azure OpenAI → the exact
   35-field JSON, plus a separate accuracy/completeness validation report.
2. **Stateless HMO medical-services chatbot** — LLM-driven profile collection with native tool calling, explicit
   review/confirmation, then Q&A grounded in the six supplied HTML files, filtered by the user's HMO and tier.

> Work in progress — see `PROGRESS.md`. Full setup instructions will be finalized here.
