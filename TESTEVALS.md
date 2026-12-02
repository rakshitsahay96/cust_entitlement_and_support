# Tests and evals

## How to run

```bash
make test          # everything under src/tests and mcp/evals
make lint-spec     # openapi.yaml structure
make postman       # Newman against a live make run
```

LLM eval (`mcp/evals/test_llm_evals.py`) runs only when `OPENAI_API_KEY` is set; otherwise it is skipped.

## What is covered

### Unit (`src/tests/unit/`)

| Area | Examples |
|---|---|
| Normalisation | `ACC-7`→`ACC-007`, status spellings, refuse unknown enums |
| Entitlements | CSV/XML parse, XML overrides CSV, DTD refused, cache/TTL/stale |
| Escalation rules | Full priority×tier table; P1 needs no entitlement |
| Pagination | Sort orders, keyset stability, forged cursors |
| Resilience | Retry, backoff jitter, breaker open/half-open/close |
| Store | Idempotency claim/replay/mismatch/expiry; append-only audit; outbox |
| Webhooks | Sign/verify, skew window, dispatcher retries, payload has no free text |
| Rate limit | Fixed window, per-caller isolation |

### API (`src/tests/api/`)

Auth (alg `none`, wrong aud, expired, scope matrix), customer aggregation and ARR redaction, usage degradation, sample question + near misses, search validation (including misspelt filters), comments idempotency (including lost upstream answer), escalate rules/ETag/outbox, rate limits, audit trail, circuit breaker fail-fast.

### Contract (`src/tests/contract/`)

- Every example in `openapi.yaml` validates against its schema (`openapi-schema-validator` OAS 3.1).
- Live responses: documented status, content type, body schema, for happy paths and the main error paths.

### MCP (`src/tests/mcp/`, `mcp/evals/`)

Guardrails (PII, injection, confirmation tokens), tool catalogue, sample question via `search_cases`, confirmation gate on writes, ARR withheld, deterministic evals for tool choice / near-miss precision / injection does not bypass rules.

### Postman

Functional checks: health, customer (support vs finance), sample question, comment + replay, escalate + 409 + 428, scope denial. `make postman` mints tokens and runs Newman.

## Sample-question scoring

| Check | Pass |
|---|---|
| Exact case ID set | `{CS-10231, CS-10240, CS-10255, CS-10262, CS-10270}` |
| Customer names | Globex, Acme, Northwind, Contoso |
| Near miss excluded | e.g. CS-10263 (47h) absent unless age filter relaxed |
| LLM tool call | `search_cases` with P1, platinum, 48h, 90d (see `test_llm_evals.py`) |

Demo transcript: [`mcp/demo/transcript.md`](mcp/demo/transcript.md).

## Failure case (real)

Passing `support_tier=Platinum` (Title Case) returns **400** naming `query.support_tier`. Observed when the early browser console used Title-Case dropdown values, and reproducible any time an LLM mirrors English capitalization. Fix: lower-case enums in the contract, MCP instructions, and a 400 that does not silently ignore the parameter. Documented in the demo transcript.
