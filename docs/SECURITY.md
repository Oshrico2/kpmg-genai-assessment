# Security and privacy

This is a local assessment demo, not a certified system. Nothing here claims formal compliance or perfect
anonymization. The goal is to **avoid unnecessary transfer of personal data to the LLM and to logs**, and to make the
remaining risk explicit and tested.

## Data flows and trust boundaries

| Boundary | What crosses | Protection |
|---|---|---|
| Browser → Chat | full chat state (the user's own data) + message | strict schema, size limits, CORS allowlist, server re-validates everything |
| Browser → Streamlit → Extraction | uploaded file | content sniffing, size/page caps, not persisted, not logged |
| Extraction → **Azure Document Intelligence** | **the original document** | required by the assignment (cloud OCR). Disclosed in the UI. Use synthetic/authorized documents only |
| Extraction/Chat → Gateway | **masked** messages/layout/query text | origin sanitizer + origin guard (incl. known values) |
| Gateway → Azure OpenAI | the same masked payload | second, independent guard (patterns, canaries); fail closed |
| Services → logs/metrics | allowlisted scalar fields only | JSON formatter drops everything else; third-party messages and exception text suppressed |

## Request-local opaque references

- `RefMap` exists only within one request in the origin service. Tokens like `[[D3_k7q2]]` encode kind + counter +
  a random per-request nonce — no value material, no hashes (low-entropy IDs would be brute-forceable).
- The model receives a *legend* (kind, script, digit count) but never the values.
- Model outputs are resolved only against this request's map; unknown, malformed, cross-request, assistant-minted
  or wrong-kind references are rejected. Literal digits are never accepted where a reference is required; a literal
  name is accepted only if it literally appears in the user's own message.
- Users cannot forge tokens: any `[[...]]` typed by a user is neutralized before sanitization.
- Restoration happens only in the origin service, only into the final JSON/profile, never into an outbound payload.

## What gets masked

**Chat (collection):** all digit runs; e-mails; profile values already collected (exact/normalized match); every word
not in the allowlist (frequent EN/HE words from `wordfreq` + domain terms) — i.e. unknown words are masked by default;
a denylist of common given names/surnames that are also frequent words; capitalized Latin words mid-sentence; up to
three words after a name cue ("my name is", "שמי", "קוראים לי", "שם משפחה" …).
**Chat (Q&A):** known profile values, digit runs ≥ 5, e-mails, unknown non-KB words; only HMO + tier are sent as
profile context. Onboarding history is never sent in Q&A.
**Documents:** every token that is not printed form text (label vocabulary derived from the blank form, plus
position-matched pre-printed digits) — including free-text narratives and diagnoses.

## Egress guard (fail closed)

Runs on the final payload (message contents, tool arguments, tool definitions, embedding inputs). Pattern checks
everywhere: e-mails, 7+ digit sequences (phones/IDs/cards; known public HMO numbers allowlisted), checksum-valid
Israeli IDs, canary markers. Known-value checks (origin only) on request-specific content. Any finding — or any
exception in the scanner — blocks the call with `PRIVACY_BLOCKED`; findings carry categories only.

## Other controls

- Prompt injection: documents, HTML and messages are treated as data (prompts say so); tool names/arguments are
  allow-listed and schema-checked; the model cannot widen the HMO/tier filter; client-supplied roles other than
  user/assistant are rejected; the server builds all system/tool messages.
- Confirmation integrity: QA requires a complete valid profile and an HMAC-SHA256 token over (profile, revision)
  issued only after an explicit confirmation; corrections bump the revision and invalidate review/confirmation.
- Output safety: the chat component renders all text with `textContent` (never HTML); Streamlit shows JSON as code.
- Secrets: only in the local git-ignored `.env` (mode 600); each container gets only its own credentials; keys are
  `SecretStr`; preflight output is redacted; `scripts/secret_scan.py` runs in CI and before commits.
- No raw provider errors are returned or logged (they can echo request content); SDK debug logging is silenced.

## Verified by tests (offline)

Canary identities never appear in captured provider payloads (chat collection, Q&A, extraction PDF/JPG, 15 parallel
users); a simulated sanitizer miss is blocked by the guard with zero provider calls; the Gateway blocks raw IDs on its
own; forged/foreign/hallucinated references are rejected; forged `qa` state is downgraded; logs and metrics contain no
canary values; HTML/script input is rendered as text. Sanitizer span recall on a small hand-labeled HE/EN set: see
`evals/reports/chat_mock_*.json`.

## Residual risks (honest list)

- Names that are frequent dictionary words (e.g. "חן", "Rose") appearing *without* a cue in free text may stay
  visible until they become profile values.
- Indirect identifiers (rare job + city + date combinations) are not detected as such.
- OCR mistakes can split or merge tokens; a value misread as a printed label word would remain visible.
- Third-party names inside narratives are masked only because they are not frequent words.
- Browser-held state is not proof of identity or membership; there is no authentication (out of scope).
- The live budget is single-instance; Azure-side quotas are the real backstop.
