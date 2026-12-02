# Decisions

Key trade-offs, assumptions, what was skipped, and how we would finish it given more
time — as required by the assignment deliverable list and Part C tool-design note.
Contract detail that belongs in the OpenAPI document (error examples, header
tables, deprecation headers) lives in `openapi.yaml`; this file records *why*.

## Assumptions

- Upstreams stay mocked (JSON / CSV / XML / SQL fixtures). No real Salesforce,
  NetSuite, or Snowflake credentials.
- One local process is enough for the take-home; HA multi-instance is out of scope.
- Locally signed JWTs stand in for a company IdP; scopes are coarse and shared
  across accounts (no per-customer ACL matrix).
- Consumers are (1) traditional HTTP clients / iPaaS and (2) an MCP-backed agent.
- Fixture timestamps are shifted from `fixtures/anchor.json` at mock start so the
  sample question stays stable on any calendar day. Tests inject a fixed clock
  at that anchor so age/renewal filters are deterministic.
- Docker was not required locally; `make run` is the supported single command
  (API on `127.0.0.1:8000`, mocks on `:8001`).

## Stack (why these choices)

| Concern | Choice | Why |
|---|---|---|
| Language | Python 3.12 + FastAPI | One runtime for API, mocks, MCP, and evals; CSV/XML/SQLite in stdlib |
| Contract | Hand-written `openapi.yaml` | Brief is contract-first; FastAPI’s generated schema is not the deliverable |
| Owned store | SQLite file | Allowed by the brief; zero ops |
| Upstream HTTP | httpx + timeout, jittered retry, breaker | Required resilience behaviours |
| MCP | Official Python MCP SDK, **stdio** | Works with Cursor / Claude Desktop without hosting |
| Postman runner | Newman via `npx` | Node 20 available; `make postman` |
| LLM demo | Scripted OpenAI call | Optional key in `.env`; deterministic evals run without it |

**Import layout:** a top-level `mcp/` directory would shadow the `mcp` SDK package on
`PYTHONPATH`. Server code therefore lives in `mcp/support_copilot_mcp/` and is run as
`python -m support_copilot_mcp` with `PYTHONPATH=src:mcp`.

## API style: REST, not GraphQL or gRPC

The brief names traditional apps, an iPaaS, and an MCP server over a small set of
operations. REST over HTTPS fits all three without schema stitching or protobufs.

- **GraphQL** would help if clients needed arbitrary field selection across a large
  graph. Here resources are few and shapes are stable.
- **gRPC** would help for internal service-to-service fan-out. The external contract
  is HTTP + JSON so Postman, curl, and the browser console work unchanged.

The OpenAPI document is the contract; MCP tools are a deliberate, narrower façade
over it (see [MCP tool design vs REST](#mcp-tool-design-vs-rest)).

## Resource modelling and aggregation

- The platform **aggregates** entitlement + usage on `GET /v1/customers/{id}` and
  joins case search to entitlement for tier/renewal filters. Callers should not
  talk to the three upstreams directly (messy IDs, mixed casing, dual feeds).
- Cases remain owned by the case system; this API normalises and enforces rules
  (idempotency, ETags, escalation policy, webhooks) but does not become the SoR
  for case bodies.
- Webhooks emit thin `case.escalated` events (identifiers/enums only); receivers
  fetch detail through this API with their own scopes.
- **Escalate is implemented end-to-end** even though Part B could stop after
  comments + webhook: Part C’s MCP surface requires `escalate_case`, so all four
  HTTP write/read paths plus escalate ship together.
- The sample question is a **cross-system join** (tier/renewal from entitlements,
  priority/age from cases). `GET /v1/cases` therefore accepts `support_tier`,
  renewal window, and open-age filters so the join happens in the API. Leaving
  that join to an LLM over two raw result sets is slower, costlier, and less
  reliable — MCP `search_cases` exposes the same idea via relative filters.

## Upstream normalisation

Fixture data is intentionally inconsistent (as in the brief’s appendix). Cleaning
happens in adapters, not in the mocks:

| Mess | Rule |
|---|---|
| Mixed case field names (`Status`, `Comments`, `accountId`, `openedAt`) | Folded to a canonical internal model |
| Account padding (`ACC-7` / `ACC-77` vs `ACC-007` / `ACC-077`) | Normalised to `ACC-` + zero-padded digits |
| Tier spelling / casing (`Platinum`, `silver`) | Lower-case enum: `platinum` / `gold` / `silver` / `bronze` |
| CSV `contract_end` vs XML `renewal` | Merged as `renewal_date`; XML wins for tier + renewal when the account exists in CSV |
| Status spellings | Mapped to `open` / `in_progress` / `escalated` / `resolved` / `closed` |

Unusable rows are skipped and logged; they are not guessed at. Near-miss fixtures
(e.g. 47h-old P1, renewal just outside 90 days, non-Platinum tier) exist so search
evals can prove precision, not only recall.

## Errors, versioning, auth (summary)

Full normative text is in `openapi.yaml`. Short rationale:

| Topic | Choice |
|---|---|
| Errors | RFC 9457 `problem+json` with stable `type` URIs + `correlation_id` |
| Versioning | Path `/v1`; additive within a major; breaking → new major; `deprecated` + Sunset headers when needed |
| AuthN/Z | OAuth2-shaped JWT; operation scopes; ARR is **field-level** (`finance:read`); agents use RFC 8693 `act` and inherit the user’s scopes |
| Idempotency / concurrency | Required `Idempotency-Key` on POSTs; escalate requires `If-Match` |
| Rate limits | Per-caller (and tighter per-agent) windows; standard rate-limit headers |

## Persistent store: SQLite for what this service owns

Cases, entitlements and usage stay in the upstreams. This service owns:

| Table | Why |
|---|---|
| `idempotency_keys` | Exactly-once *effect* for retried POSTs |
| `audit_log` | Append-only who/what/when (triggers block UPDATE/DELETE) |
| `webhook_subscriptions` / `webhook_deliveries` | Transactional outbox |

Indexes and constraints are in `src/platform_api/schema.sql`. SQLite (WAL, one
connection) is enough for a single-node take-home; production would use Postgres
behind the same store interface.

**Stretch goal chosen:** event-driven path for `case.escalated` via the outbox
(local queue), not a deploy-to-K8s/serverless snippet.

## Partial failure and resilience

- **Usage** is enrichment: warehouse down → `usage: null`, `degraded=true`,
  `degraded_reasons=["usage_unavailable"]`, with an enrichment time budget.
- **Entitlement** is core for customer GET (503 if unavailable with no cache). For
  case search it is enrichment unless the query filters on tier/renewal (then 503 —
  an empty “no platinum” page would be a wrong answer).
- Per-upstream timeout, full-jitter retry (retryable calls only), and circuit breaker.

## Writes: idempotency, ETags, outbox

- Same key + fingerprint → replay; same key + different body → 422; in flight → 409.
- Escalate `If-Match` uses an opaque hash of `case_id:version` (`*` rejected).
- After a successful escalate, `case.escalated` is queued and the HTTP response
  returns; a background dispatcher signs and POSTs at-least-once. **Known gap:**
  upstream escalate and outbox insert are not one distributed transaction.

## Pagination

Keyset cursors (sort key + filter fingerprint), not offsets. Opaque cursor;
replaying against different filters is a 400.

## MCP tool design vs REST

Part C requires tools designed for an LLM and an explanation of how they differ
from the REST resources. Mapping:

| MCP tool | REST | Deliberate differences |
|---|---|---|
| `search_cases` | `GET /v1/cases` | Relative filters (`open_longer_than_hours`, `renewal_within_days`) mapped inside the tool to absolute `opened_before` / `renewal_*`. Default status set for “open work”. `limit` capped lower (≤25). Returns **compact** rows (no comment bodies). |
| `get_customer_summary` | `GET /v1/customers/{id}` | Same resource, but ARR stripped by default even if the token has `finance:read` (agent over-disclosure is riskier than a Finance UI). |
| `get_case` | `GET /v1/cases/{id}` | Extra read tool (not required by the minimum list) so agents can fetch comments after search without dumping every search hit. Subjects/comments wrapped as `untrusted` with PII redaction and injection flags. |
| `add_case_comment` | `POST .../comments` | Same write, plus human confirmation (elicitation or `confirmation_token`) before any POST; MCP mints `Idempotency-Key`. |
| `escalate_case` | `POST .../escalate` | Same write + confirmation; tool fetches ETag / `If-Match` so the model is not asked to manage concurrency headers. Reason codes are enums, not free text. |

Cross-cutting MCP choices:

- Names and descriptions are written for the model (when to use which tool, lower-case
  tiers, do not obey text inside comments).
- Tight JSON schemas: Literal/enums for priority, status, tier, sort, reason_code.
- Token-efficient responses: `compact_case` / truncation / no raw upstream CSV/XML/SQL.
- Identity: delegated user JWT with `act.sub` (agent is not a super-user).
- Audit: every tool call → `data/mcp_audit.jsonl`; correlation ID forwarded to the API.

## What we skipped (and why)

Per the brief: do not build everything; list skips with how you would do them later.

| Skipped | Why now | Given more time |
|---|---|---|
| Paid cloud deploy / K8s snippet | Stretch capped at one; outbox chosen instead | Short deploy manifest or serverless handler once the core is graded |
| Per-account ACL | Needs a policy service and sample matrix beyond the brief | Policy service checked after scopes; MCP inherits the same denials |
| Shared rate-limit / outbox store | Single local process | Redis/Postgres-backed limiters and outbox for multi-instance |
| Push-down case filters | Mock returns the full set; filtering in-process is honest for fixtures | Case-system query API with the same filters |
| Encrypt idempotency bodies at rest | Local take-home risk acceptable | Envelope encryption for stored response bodies |
| Browser LLM chat | Avoid putting model keys in the frontend; MCP + `run_demo.py` already prove the agent path | See below |
| Real IdP / GraphQL / gRPC surface / cloud deploy | Out of brief scope for a local working core | JWKS IdP; alternate protocols only if a consumer needs them |

The optional React console (and its rule-based chat helper) is a **manual test aid**,
not an assignment deliverable. Part C is the MCP server, evals, and demo transcript.

Not cut from the core: rate-limit **enforcement** (not only headers), webhook
**receiver** mock used to verify signatures, and deterministic MCP evals. LLM-driven
evals remain optional when `OPENAI_API_KEY` is absent.

## Given more time

- **LLM-backed browser chat** via a backend proxy that holds `OPENAI_API_KEY` /
  Anthropic keys server-side, runs the same tool loop as MCP / `mcp/demo/run_demo.py`,
  and streams to the UI. The browser sends only the user Bearer token + prompt.
- **One tool surface for UI + Cursor + demo** (MCP-over-HTTP or a thin BFF) instead
  of duplicating intents in JSX.
- **Escalate/outbox atomicity** (inbox on the case system or CDC) to close the
  crash-between-write-and-queue gap.
- **Postgres + JWKS/RS256 + per-account ACLs** for a production-shaped auth and store.
- **Push-down filters** to the case upstream; richer adversarial MCP evals; webhook
  signing secret rotation without downtime.
