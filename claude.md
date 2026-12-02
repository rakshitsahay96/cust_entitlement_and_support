# Project notes for assistants

Use this file when helping on this repo. Prefer the author’s documented judgment
in `DECISIONS.md`, `SECURITY.md`, and `openapi.yaml` over inventing new patterns.

## What this is

Customer Entitlement & Support Case API: contract-first FastAPI platform in front
of three mocked upstreams (cases, entitlements, usage), plus an MCP server for a
Support Copilot agent. Optional React console under `frontend/` for manual `/v1`
exploration.

## Working rules

- Keep secrets in `.env` only. Never print, commit, or paste token/secret values.
- Prefer `127.0.0.1` over `localhost` for local URLs.
- Do not add paid cloud deploy or real company/upstream credentials.
- Cases / entitlements / usage stay in mocks + fixtures; `data/platform.db` only
  holds idempotency, audit, and webhook outbox state.
- Match `openapi.yaml` for public HTTP shapes; do not “fix” the contract casually.
- MCP tools are a narrower façade over REST (relative filters, compact payloads,
  confirmation on writes). See `DECISIONS.md`.
- Put MCP server code in `mcp/support_copilot_mcp/` (not a module named `mcp`) so
  the official MCP SDK import is not shadowed.
- Normalise messy upstream IDs/casing in adapters; keep mocks faithful to the
  inconsistent fixtures.

## How to run

```bash
make install
make run          # mocks :8001 + API :8000
make -s token PERSONA=support
make test
make ui           # optional console :5173 (needs make run)
make mcp          # MCP stdio server (needs token env; see README)
```

## Where things live

| Area | Path |
|---|---|
| Contract | `openapi.yaml` |
| Platform API | `src/platform_api/` |
| Mocks + fixtures | `src/mocks/`, `fixtures/` |
| MCP + demo/evals | `mcp/` |
| Postman | `postman/` |
| Docs | `README.md`, `DECISIONS.md`, `SECURITY.md`, `TESTEVALS.md`, `AI_USAGE.md` |

## Verification habits

- Prefer failing tests over guessing (`make test`, contract tests, Postman/Newman).
- For HTTP behaviour: in-process test harness first, then a live `make run`.
- When a library API may have changed, read the installed package before coding.
- After substantive edits, keep `AI_USAGE.md` honest: what the assistant suggested,
  what was wrong, and how it was verified — without framing the project as an
  automated phased build.

## Do not

- Replace judgment-heavy choices (scopes, degradation, outbox, MCP guardrails)
  without updating `DECISIONS.md` / `SECURITY.md`.
- Dump raw upstream CSV/XML/SQL into MCP tool results.
- Put model API keys in the browser; any future LLM UI chat must proxy server-side.
