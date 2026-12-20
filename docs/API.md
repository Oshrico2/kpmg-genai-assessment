# API

All services: JSON, versioned paths, OpenAPI at `/docs` and `/openapi.json`, correlation via `X-Request-ID`
(accepted if well-formed, otherwise generated; echoed in responses and propagated to the Gateway). `/health` (liveness)
and `/ready` (configuration-only readiness) never call Azure.

## Error envelope

```json
{"error": {"code": "PRIVACY_BLOCKED", "message": "For your privacy, …", "message_he": "לשמירה על פרטיותך, …",
           "detail": "israeli_id", "requestId": "9f2c…"}}
```

| Code | HTTP | Meaning |
|---|---|---|
| `VALIDATION_ERROR` | 422 | schema violation (detail lists field paths/types, never values) |
| `PAYLOAD_TOO_LARGE` / `UNSUPPORTED_MEDIA_TYPE` / `CORRUPT_FILE` / `TOO_MANY_PAGES` | 413/415/422/422 | upload problems |
| `STATE_INVALID` | 409 | unusable client state |
| `PRIVACY_BLOCKED` | 422 | egress guard finding (categories only) |
| `RATE_LIMITED` / `TIMEOUT` / `PROVIDER_UNAVAILABLE` | 429/504/503 | transient provider/network (after bounded retries) |
| `PROVIDER_AUTH` / `PROVIDER_NOT_FOUND` / `PROVIDER_BAD_RESPONSE` | 502 | configuration or unusable output |
| `CONTENT_FILTERED` | 422 | the provider's content filter refused the request or withheld the completion (not retried). The Chat API does not return it: it answers with a polite refusal (200) and the unchanged state |
| `BUDGET_EXCEEDED` / `LIVE_DISABLED` / `INDEX_MISSING` / `INDEX_MODE_MISMATCH` | 429/503/503/503 | guards (mismatch = mock index with live Gateway or vice versa) |

## Extraction — `POST /v1/extract` (multipart `file`)

Limits: 10 MB, 4 pages, PDF or JPEG by content. Response:

```json
{
  "requestId": "…", "mode": "live|mock",
  "data": { "lastName": "", "firstName": "", "…": "exact 35-leaf object" },
  "validation": {
    "schema_valid": true, "total_fields": 35, "filled_fields": 21, "empty_fields": 14,
    "fields_with_warnings": 1, "rejected_values": 0,
    "fields": [{"path": "idNumber", "status": "extracted_with_warning", "evidence_refs": ["[[D12_ab12]]"],
                "min_ocr_confidence": 0.97, "warnings": ["id_checksum_failed"]}],
    "ocr": {"source": "azure-di:prebuilt-layout+ocrHighResolution", "pages": 2, "pages_sent_to_llm": [1], "words": 412, "…": "…"},
    "model_route": {"attempts": [{"model_alias": "full", "route_reason": "extract:complex", "…": "…"}],
                    "escalation_reason": null, "prompt_version": "extract_v3"},
    "note": "Runtime checks verify structure, evidence traceability and formats …"
  }
}
```

Field statuses: `extracted`, `extracted_with_warning`, `empty_no_evidence`, `rejected_unsupported`.
Warnings worth knowing: `id_checksum_failed` / `id_not_9_digits` (the value is kept as read),
`leading_zero_restored` (a complete phone number did not start with 0; the 0 was restored),
`label_mismatch` (the value is printed under another field's column header and the model kept its mapping),
`duplicate_of_other_column` (the model returned one printed table value in two fields; it was kept only in the field
of its column header and the other field is `rejected_unsupported`),
`trimmed_adjacent_label_text`, `invalid_date`, `mobile_format_unexpected`; report-level
`high_resolution_ocr_unavailable_used_standard`. `escalation_reason` is set only when a second model call was made and may be `schema_invalid`, `evidence_unmapped`
or `label_conflict`.

## Chat — `POST /v1/chat`

Request (the browser sends its whole state every turn):

```json
{"state": {"phase": "collect", "profile": {"firstName": "", "lastName": "", "idNumber": "", "gender": null,
           "age": null, "hmo": null, "cardNumber": "", "tier": null},
           "history": [{"role": "user", "content": "…", "phase": "collect"}],
           "profileRevision": 0, "review": null, "confirmation": null},
 "event": "message", "message": "I am a Maccabi Gold member", "locale": "en"}
```

`event: "confirm"` + `reviewRevision` confirms the summary currently shown. Limits: message ≤ 2000 chars, history ≤ 40
items (user/assistant only), body ≤ 256 KB. Response:

```json
{"requestId": "…", "mode": "live|mock", "reply": "…", "state": {"…": "next state (replace the client copy)"},
 "sources": [{"id": "dentel_services:r2:maccabi:gold", "file": "dentel_services.html", "category": "מרפאות שיניים",
              "service": "סתימות", "service_en": "Dental fillings", "hmo": "maccabi", "tier": "gold", "score": 0.83}],
 "events": [{"type": "show_review", "revision": 3}], "fieldStatus": {"idNumber": "valid", "age": "missing"}}
```

Event types: `show_review`, `phase_changed`, `profile_invalidated`, `notice` (`confirmation_required`,
`invalid_client_value_cleared`). CORS: exact origins from `CHAT_CORS_ORIGINS`, no credentials.

## AI Gateway (internal network only)

- `POST /internal/chat` — `{purpose: extract|collect_user|qa|preflight, messages, tools?, tool_choice?,
  response_format?, max_output_tokens, temperature, route: {complexity, strategy, escalate, escalation_reason},
  prompt_version}` → `{content, tool_calls, finish_reason, model_alias, route_reason, mode, attempts[], usage}`.
- `POST /internal/embeddings` — `{purpose: kb_index|query|preflight, inputs[≤64]}` → `{vectors, dimensions, mode, usage}`.
- `GET /internal/metrics/summary`. Optional shared secret header `X-Internal-Token` (`GATEWAY_INTERNAL_TOKEN`).

## Metrics

`GET /v1/metrics/summary` (Extraction, Chat) and `/internal/metrics/summary` (Gateway): request counts, p50/p95,
model/purpose distribution, route reasons, escalations, tokens, cost status, tool outcomes, RAG stats, privacy blocks,
errors. Local use only — not a public admin interface.
