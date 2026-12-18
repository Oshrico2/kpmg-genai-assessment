# CLAUDE.md — durable development rules

Source of truth (in order): the original KPMG assignment `readme.md` (local, not committed; see `phase1_data/README.md`),
then the owner's local master plan `KPMG_Claude_Code_Implementation_Plan.md` (local, git-ignored), then `docs/DECISIONS.md`.

## Non-negotiables
- Python 3.12, FastAPI x3 (`services/extraction` :8001, `services/chat` :8002, `services/ai_gateway` :8003 internal), one Streamlit UI (:8501).
- Native `openai` (AsyncAzureOpenAI) and `azure-ai-documentintelligence` SDKs only. No LangChain/LlamaIndex/agent frameworks/MCP/other LLM providers.
- Only the AI Gateway holds Azure OpenAI credentials; only Extraction holds Document Intelligence credentials.
- **No live Azure calls** (OCR, chat, embeddings, index build, evals) without the owner's explicit, bounded approval.
  Default `AI_MODE=mock`. Tests and CI never need credentials.
- Chat is stateless: profile/history live in the browser component's JS memory only. No server sessions, no
  `st.session_state` for chat data, no web storage, no DB/Redis/vector DB.
- Privacy: origin services mask PII (request-local opaque refs) **before** anything reaches the Gateway; the Gateway runs a
  second fail-closed egress guard. Never send raw identifiers to an LLM or log them. Restore refs only in the origin service.
- Exact 35-leaf extraction JSON (see `shared/contracts/extraction.py`); validation metadata stays outside it.
- Logs: allowlisted structured fields only (no message text, profile values, OCR text, prompts, tool args, raw exceptions).

## Workflow
- `make check` (ruff + pytest) before every commit. Never mark mock results as live evidence.
- Commit identity is repo-local (Oshrico2 noreply). Push only to the private `origin` (Oshrico2/kpmg-genai-assessment).
- Never commit `.env`, the assignment ZIP/PDF/HTML, uploads, logs, metrics, private eval reports or the generated index.
- Update `PROGRESS.md` and `docs/REQUIREMENTS.md` after each milestone.
