# Extraction eval — mock / smart

_MOCK run: OCR from PDF text layer and a heuristic mapper instead of Azure OpenAI. Demonstrates the evaluation method; it is NOT a measurement of model accuracy._

- run: 2026-12-18T10:16:39Z, documents: 8, prompt: extract_v1
- exact match on answerable fields: 0.8481 (134/158)
- precision of non-empty predictions: 0.9054
- recall / completeness: 0.8481
- false-fill rate on blank fields: 0.0164 (2/122)
- provider chat calls: 8, latency p50/p95 ms: 12/24

| case | correct | missed | wrong | false fill | escalation |
|---|---|---|---|---|---|
| syn_en_full.pdf | 19 | 4 | 4 | 1 | - |
| syn_en_full.jpg | 19 | 4 | 4 | 1 | - |
| syn_he_full.pdf | 29 | 2 | 1 | 0 | - |
| syn_he_full.jpg | 29 | 2 | 1 | 0 | - |
| syn_he_invalid.pdf | 12 | 0 | 1 | 0 | - |
| syn_he_invalid.jpg | 12 | 0 | 1 | 0 | - |
| syn_he_partial.pdf | 7 | 0 | 0 | 0 | - |
| syn_he_partial.jpg | 7 | 0 | 0 | 0 | - |
