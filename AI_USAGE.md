# AI Usage

Coding assistants (Cursor) were used as a force-multiplier for boilerplate,
lookups, and first drafts. Design choices, trade-offs, and acceptance of
behaviour live with the author — see `DECISIONS.md` and `SECURITY.md`. Assistants
were not treated as authoritative; suggestions were reviewed, tested, and often
changed or rejected. This file records concrete mistakes in assistant output and
how those were caught and fixed.

## What assistants helped with

- Drafting and iterating on OpenAPI wording, platform code, mocks, tests, MCP
tools/guardrails, Postman checks, and docs.
- Speeding up refactors once the intended behaviour was clear (enrichment budget,
problem audit detail, MCP confirmation flow, outbox dispatcher).
- Scaffolding a small **rule-based** chat panel in the React console for manual
`/v1` exploration (not the Part C MCP/LLM deliverable).

## Mistakes in assistant output (detailed)

### Environment and tooling

| Mistake | What went wrong | How I caught it | Fix |
|---|---|---|---|
| `localhost` / wrong bind defaults | Assistant preferred `localhost` and at one point odd ports. On this machine connections to `[::1]` were reset while the process listened on IPv4, so health checks and Postman looked “down” while the server was up. | Server logs showed no incoming requests; probed IPv4 vs IPv6 separately. | Standardised on `127.0.0.1:8000` / `:8001` everywhere (Makefile, settings, docs, console proxy). |
| Python version guess | Planned around whatever `python3` resolved to (3.10) without listing other installs. 3.10 is EOL; 3.12 and 3.13 were already present. | Checked `python3.12 --version` before creating `.venv`. | Locked the project venv to **Python 3.12**. |
| Vite major bump | Nearly installed Vite 7, which requires Node ≥20.19; machine has Node 20.16. | Read `engines` in the candidate package before install. | Pinned **Vite 6.4.x**. |
| `openapi-core` for contract tests | A dry-run would have **downgraded** `openapi-spec-validator` and related lockfile pins; a sandboxed install then hit write-permission errors mid-replace. | Aborted before committing a broken lockfile. | Kept existing OAS 3.1 stack and wrote a thin checker on `openapi-schema-validator` + `referencing`. |
| Sandboxed background servers | First browser-console bring-up started API/UI inside a command whose children died when the shell returned, so the UI got connection errors. | `curl` showed nothing listening. | Restarted as proper long-lived processes (`make run` / `make ui`). |
| Accessible idempotency control | Wrapped the Idempotency-Key input and “New key” button in one `<label>`, polluting the accessible name. | Browser accessibility snapshot. | Split to `<label htmlFor>` + separate button. |

### Platform API and resilience

| Mistake | What went wrong | How I caught it | Fix |
|---|---|---|---|
| Port collision misread as “routes 404” | After a rewrite, `make run` collided with an older process still bound to `:8000`, so new routes appeared missing. | Checked `lsof` / terminal metadata; verified the new app on spare ports instead of killing the wrong process blindly. | Documented using `127.0.0.1` and restarting cleanly; validated on `:8010`/`:8011` when needed. |
| Usage retries stalling customer GET | With usage mock `mode=slow` (~3s) and a short per-attempt timeout, optional enrichment could retry long enough that the whole customer response waited ~4s before degrading. | Timed with `curl` under fault injection. | Added an **enrichment budget** so optional usage cannot block the response indefinitely. |
| Incomplete audit on escalate refusals | 422 escalation refusals were audited without the problem slug/reason until middleware recorded `state["problem"]`. | Inspected `make audit` after a deliberate 422. | Middleware + escalate route now attach problem detail to the audit row. |
| Comment validation field paths | Pydantic errors for the comment `body` field were reported as `body` instead of `body.body` because prefix logic treated a leading `body` as already prefixed. | Parametrized unit/API tests failed. | Always insert the JSON-pointer prefix in `validation_errors`. |
| Non-ASCII `Idempotency-Key` in tests | Test sent a Unicode string header; httpx requires ASCII (or raw bytes). | `UnicodeEncodeError` in the test client. | Switched the test to raw bytes. |
| Circuit-breaker recovery test | Advanced `FixedClock` but the breaker uses `time.monotonic`, so the test never observed half-open. | Assertion failed. | Test now rewinds the breaker’s monotonic timestamp. |
| ASGI “timeout → 504” assumption | Assumed in-process ASGI would honour httpx read timeouts against `asyncio.sleep` in the mock; it returned 200. | Test expectation failed. | Inject `ReadTimeout` through the transport tap (same code path as a real timeout). |

### MCP, evals, and demo

| Mistake | What went wrong | How I caught it | Fix |
|---|---|---|---|
| Stale FastMCP import | Generated `from mcp.server.fastmcp import FastMCP`; installed `mcp` 2.3.0 renamed that surface to `MCPServer` and raises a migration error. | Import failure on first MCP bring-up. | Inspected the installed package; coded against `MCPServer`. |
| `CallToolResult.isError` | Used the v1 attribute name; v2 exposes `is_error`. | `AttributeError` in MCP tests. | Renamed to `is_error`. |
| Relative filters vs fixed API clock | MCP `relative_to_absolute` used wall-clock `now` while the API/tests pin a fixture anchor, so the 47h near-miss (`CS-10263`) leaked into the sample-question answer. | Eval/test assertion failed. | Tools take an injectable `now`; tests pass the stack clock. |
| Phone redaction gap | First phone regex missed forms like `+1 555 0100`. | Dedicated unit test failed. | Rewrote the regex and rechecked. |
| ARR eval false failure | Asserted `"arr_usd" not in json.dumps(customer)`, but `redacted_fields` still contains the string `entitlement.arr_usd`. | Eval failed while ARR was correctly omitted from entitlement. | Assert on the entitlement object / numeric value, not a raw substring search. |
| Title-Case `support_tier` | English “Platinum” (and an early console dropdown) produced `support_tier=Platinum` → API **400**. An LLM that mirrors capitalization hits the same failure. | Reproduced with curl; documented in `mcp/demo/transcript.md` and `TESTEVALS.md`. | Lower-case enums in the contract, MCP instructions, and demo system prompt; 400 names the field (never silently ignored). |

### Browser console chat (rule-based helper)

These were caught by **manual UI testing**, not by the assistant noticing on its own.

| Mistake | What went wrong | How I caught it | Fix |
|---|---|---|---|
| Writes never implemented | First chat only did reads (customer/case lookup + sample search). “Add comment on CS-…” matched the case-ID path and ran `GET`, so nothing was posted. | Tried to add a comment via chat; case body unchanged. | Added comment intent → `POST /v1/cases/{id}/comments` with `Idempotency-Key`. |
| Escalate never implemented | “Escalate case CS-… for sla breach…” similarly became a GET. | Escalation status unchanged after chat. | Escalate intent: GET for ETag, then `POST .../escalate` with `If-Match`; map `sla breach` → `sla_breach`. |
| Hard-coded 90-day sample only | Matcher required the literal `90`, so “renewal in 30 days” fell through to help text. | Tried the 30-day phrasing in chat. | Parse hours/days from the prompt into `opened_before` / `renewal_to`. |
| “all p2 cases” ignored | `looksLikeSearch` required renewal/open/tier words; priority alone was not enough. Gold+P2 searches still forced default 48h/90d filters and hid most rows. | Manual searches returned help text or empty/wrong sets. | Treat priority/tier + “cases” as search; apply age/renewal only when mentioned. |
| “all … closed” dropped status | Word `all` cleared status filters, so `in_progress` rows appeared for “closed” queries. | Saw non-closed cases in the answer. | Parse explicit statuses; they override `all`. Age phrases like `open >48h` still map to unresolved only when no explicit status is named. |
| `on case CS-…` comment phrasing | Patterns required `on CS-…` with no intervening `case`, so chat did a GET again. | Comment not created. | Allow optional `case` before the ID. |
| Customer summary formatter | “Get summary for ACC-007” hit the right endpoint, but the UI formatter expected `{customer, account_id}` while the API returns `{id, name, entitlement}`. | Summary showed “unknown” despite a 200. | Aligned `summarizeCustomer` to the OpenAPI customer shape. |

## How output was verified

1. Prefer failing automated tests over visual inspection (`make test`, contract

   tests, Newman/`make postman` against a live stack).
2. Confirm HTTP behaviour with the in-process harness and/or `curl` on

   `127.0.0.1`, including fault-injection for degradation paths.
3. Exercise the browser console manually for chat intents and ETag/escalate flows.
4. Never print secret values; check only presence and length in `.env`.
5. When library knowledge may be stale, read the installed package before

   accepting generated call sites.
6. Keep product judgment in `DECISIONS.md` / `SECURITY.md` — assistants draft,

   the author decides.
