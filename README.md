# Customer Entitlement & Support Case API

Take-home for **Senior AI API Platform Engineer (G7)**: a contract-first REST API in front of three mocked upstream systems, plus an MCP server so an AI agent can use the same capabilities safely.

| Surface | What it is |
|---|---|
| `GET /v1/customers/{id}` | Entitlement + usage view (ARR gated by `finance:read`) |
| `GET /v1/cases` | Search with filters, sort, cursor pagination |
| `GET /v1/cases/{id}` | Case detail with ETag |
| `POST /v1/cases/{id}/comments` | Idempotent comment |
| `POST /v1/cases/{id}/escalate` | Escalation with If-Match + outbox webhook |
| MCP tools | `search_cases`, `get_customer_summary`, `get_case`, `add_case_comment`, `escalate_case` |

## Quick start

```bash
# 1. Python 3.12+, Node 20+ (for the optional browser console / Newman)
cp .env.example .env
# .env already needs JWT_SIGNING_SECRET and WEBHOOK_SIGNING_SECRET
# (generated for you if you used the scaffold). OPENAI_API_KEY only for demo/evals.

make install
make run          # mocks on :8001 + API on :8000  (Ctrl+C stops both)

# In another terminal:
make -s token PERSONA=support          # paste into Authorization: Bearer …
curl -s -H "Authorization: Bearer $(make -s token PERSONA=support)" \
  http://127.0.0.1:8000/v1/customers/ACC-077 | jq .
```

OpenAPI docs (the hand-written contract): [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)

### Browser console

```bash
make run          # terminal 1
make ui           # terminal 2 → http://127.0.0.1:5173/
```

Paste a token from `make -s token PERSONA=support` (or `finance` / `readonly` / `integration`).

### Tests

```bash
make test         # unit + API + contract + MCP + deterministic evals (~400 tests)
make lint-spec    # openapi.yaml is valid OpenAPI 3.1
make postman      # Newman against a live `make run` (needs network for npx)
```

### MCP server

```bash
make run          # terminal 1
make mcp          # terminal 2 — stdio MCP server with a delegated token
```

Cursor config sketch: [`mcp/cursor.mcp.json.example`](mcp/cursor.mcp.json.example).

Demo (needs `OPENAI_API_KEY`):

```bash
PYTHONPATH=src:mcp .venv/bin/python mcp/demo/run_demo.py --in-process
# → mcp/demo/transcript.md
```

## Layout

```
openapi.yaml          Contract (source of truth for the HTTP API)
src/platform_api/     FastAPI app: auth, store, resilience, routes, outbox
src/mocks/            Case / entitlement / usage / webhook-receiver mocks + faults
src/devtools/         Token minting and audit viewer
src/tests/            Unit, API, contract, MCP tests
fixtures/             Cases, CSV, XML, usage SQL (date-shifted at mock start)
mcp/support_copilot_mcp/   MCP server
mcp/evals/            Deterministic + LLM evals
mcp/demo/             Demo script + transcript
postman/              Collection + local environment
frontend/             React console for manual exploration
```

## Sample question

> Which Platinum customers have P1 cases open for more than 48 hours and a renewal in the next 90 days?

```bash
TOKEN=$(make -s token PERSONA=support)
# Relative to "now"; fixtures are shifted so the answer is stable on any day.
curl -s -G http://127.0.0.1:8000/v1/cases \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "priority=P1" \
  --data-urlencode "support_tier=platinum" \
  --data-urlencode "status=open" \
  --data-urlencode "status=in_progress" \
  --data-urlencode "status=escalated" \
  --data-urlencode "opened_before=$(python3 -c 'from datetime import datetime,timedelta,timezone;print((datetime.now(timezone.utc)-timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ"))')" \
  --data-urlencode "renewal_from=$(date -u +%F)" \
  --data-urlencode "renewal_to=$(python3 -c 'from datetime import date,timedelta;print(date.today()+timedelta(days=90))')" \
  | jq '.data[] | {id, account_id, customer}'
```

Expected case IDs: `CS-10231`, `CS-10240`, `CS-10255`, `CS-10262`, `CS-10270`  
(customers: Globex Corporation, Acme Corp, Northwind Traders, Contoso Ltd).

## Design notes (short)

- **Contract first:** `openapi.yaml` is served as-is; FastAPI’s generated schema is disabled.
- **Owned store (SQLite):** idempotency keys, append-only audit log, webhook outbox. Cases/entitlements/usage stay in the upstreams.
- **Resilience:** per-upstream timeout, retry with full-jitter backoff, circuit breaker. Optional data (usage) degrades the response instead of failing it.
- **AuthZ:** OAuth2-shaped JWT scopes; ARR is field-level (`finance:read`). Agents use RFC 8693 `act` and inherit the user’s scopes.
- **Safe writes:** required `Idempotency-Key`; escalate requires `If-Match`; webhook delivered from an outbox at least once.
- **MCP guardrails:** delegated token, human confirmation on writes, PII redaction, injection flags, ARR withheld, output size caps, JSONL audit.

Longer rationale: [`DECISIONS.md`](DECISIONS.md). Threat model: [`SECURITY.md`](SECURITY.md). Tests and evals: [`TESTEVALS.md`](TESTEVALS.md). AI usage log: [`AI_USAGE.md`](AI_USAGE.md).

## Personas

| Persona | Subject | Scopes |
|---|---|---|
| `support` | `jdoe` | `customers:read cases:read cases:write cases:escalate` |
| `finance` | `fchen` | `customers:read finance:read cases:read` |
| `readonly` | `rlee` | `customers:read cases:read` |
| `integration` | `svc-mulesoft` | `customers:read cases:read cases:write` |

```bash
make -s token PERSONA=finance
make -s token PERSONA=support AGENT=support-copilot   # delegated agent token
make audit                                            # recent API audit rows
```

## Fault injection

```bash
curl -X PUT http://127.0.0.1:8001/_faults/usage-warehouse \
  -H 'content-type: application/json' -d '{"mode":"error"}'
# GET /v1/customers/ACC-077 → 200 with degraded=true, usage=null
curl -X DELETE http://127.0.0.1:8001/_faults
```

Modes: `ok`, `error`, `slow` (+ `latency_ms`), `flaky` (+ `fail_count`).
