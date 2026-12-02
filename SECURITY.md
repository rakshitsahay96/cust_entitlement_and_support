# Security

## Threat model (brief)

| Asset | Threat | Control in this project |
|---|---|---|
| Customer ARR | Over-disclosure | Scope `finance:read`; field omitted + `redacted_fields`; MCP strips ARR by default |
| Case comments / PII | Leak to logs, webhooks, LLM context | Audit never stores bodies; webhook payload is identifiers only; MCP redacts email/phone |
| Write actions | Replay, duplicate, confused deputy | Idempotency-Key; If-Match on escalate; agent `act` claim; human confirmation on MCP writes |
| Upstream outage | Wrong “empty” answers | Filters that need entitlement fail closed (503); usage degrades explicitly |
| Prompt injection via case text | Agent follows comment instructions | Untrusted wrappers, injection heuristics, warning on `get_case`; escalate still needs confirmation + API rules |
| Token theft | Impersonation | Tokens are bearer secrets; HS256 with pinned alg; short TTL; never logged |
| Webhook spoofing / replay | Fake escalations | HMAC over `id.timestamp.body`; 5-minute skew window; receiver dedupes on webhook-id |
| Oversized / hostile input | DoS, log injection | 16 KiB body cap; correlation ID pattern check; enums validated; unknown query params rejected |

## Authentication and authorisation

- Bearer JWT required on every `/v1` route. Missing/invalid → 401 problem + `WWW-Authenticate`.
- Scope checked after rate limit (so probing is throttled). Missing scope → 403 with `required_scopes`.
- Agents act **as** a user (`sub` = user, `act.sub` = agent). They inherit that user’s scopes; they do not get a wider grant.
- No cookies, no CORS on the API (the Vite console proxies). Responses are `Cache-Control: no-store`.

## Webhook signing

Follows the Standard Webhooks layout:

1. Reject if `|now - webhook-timestamp| > 300s`.
2. Compute `HMAC-SHA256(secret, "{id}.{timestamp}.{raw body}")`, base64.
3. Constant-time compare to each `v1,…` candidate in `webhook-signature`.

Subscriptions store a **secret reference name**, never the secret. Signing happens at send time so retries get a fresh timestamp.

## MCP-specific controls

1. **Identity propagation** — `SUPPORT_COPILOT_USER_TOKEN` with `act` claim; forwarded as `Authorization` on every API call with a new `X-Correlation-Id`.
2. **Human in the loop** — writes return `confirmation_required` (or elicitation) before any upstream POST.
3. **Prompt-injection** — subjects/comments wrapped as `untrusted: true` with a hard-coded note; heuristic flag; server `instructions` tell the model not to obey them.
4. **PII** — email and phone regex redaction before tool results leave the server.
5. **ARR** — stripped unless `SUPPORT_COPILOT_EXPOSE_ARR=true`.
6. **Output size** — hard cap (`mcp_max_output_chars`); oversized results become a truncation notice.
7. **Rate limits** — MCP-side per-minute budgets on top of the API’s per-agent limits.
8. **Audit** — every tool call → `data/mcp_audit.jsonl` (arguments sanitised: no comment/justification text).

## Secrets handling

- All secrets live in `.env` (gitignored). `.env.example` lists names only.
- `SecretStr` in settings so repr/logs do not leak values.
- The platform API settings use `extra="ignore"` so `OPENAI_API_KEY` is never loaded into the API process.
- Generate local secrets with: `python -c "import secrets; print(secrets.token_hex(32))"`.

## What a production hardening pass would add

- RS256/ES256 via the IdP’s JWKS; token revocation.
- Per-account authorisation policy.
- Encrypt idempotency response bodies at rest.
- Shared rate-limit and outbox store for multi-instance deploy.
- WAF / request body scanning at the edge.
- Red-team the injection heuristics; treat them as a backstop, not the primary control (the primary control is “never follow untrusted text” + human confirmation + server-side business rules).
