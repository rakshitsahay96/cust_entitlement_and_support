import { useMemo, useState } from 'react';

import { sendRequest } from '../api.js';

const unresolvedStatuses = ['open', 'in_progress', 'escalated'];

export default function SupportCopilot({ token }) {
  const [draft, setDraft] = useState('');
  const [messages, setMessages] = useState(() => [
    {
      role: 'assistant',
      text:
        'Ask about a customer/case, add/escalate, or search e.g. "all p2 cases" / "all p2 cases with gold support tier".',
    },
  ]);
  const [phase, setPhase] = useState('idle');

  const canSend = useMemo(() => draft.trim() !== '' && phase !== 'sending', [draft, phase]);

  async function onSubmit(event) {
    event.preventDefault();
    const prompt = draft.trim();
    if (prompt === '') return;

    setDraft('');
    setMessages((current) => [...current, { role: 'user', text: prompt }]);

    if (token.trim() === '') {
      setMessages((current) => [
        ...current,
        {
          role: 'assistant',
          text: 'Paste a Bearer token first so I can call the API endpoints on your behalf.',
        },
      ]);
      return;
    }

    setPhase('sending');
    try {
      const answer = await answerWithApi(prompt, token.trim());
      setMessages((current) => [...current, { role: 'assistant', text: answer }]);
    } catch (error) {
      setMessages((current) => [
        ...current,
        {
          role: 'assistant',
          text: `I could not complete that request: ${error.message}`,
        },
      ]);
    } finally {
      setPhase('idle');
    }
  }

  return (
    <section className="copilot">
      <header className="copilot-header">
        <h2>Support Copilot chat</h2>
        <p className="muted">Uses the same `/v1` API and bearer token as the endpoint tabs.</p>
      </header>

      <div className="copilot-messages" aria-live="polite">
        {messages.map((message, index) => (
          <article key={`${message.role}-${index}`} className={`copilot-message copilot-${message.role}`}>
            <p className="copilot-role">{message.role === 'user' ? 'You' : 'Copilot'}</p>
            <p className="copilot-text">{message.text}</p>
          </article>
        ))}
        {phase === 'sending' && (
          <article className="copilot-message copilot-assistant">
            <p className="copilot-role">Copilot</p>
            <p className="copilot-text">Thinking…</p>
          </article>
        )}
      </div>

      <form className="copilot-form" onSubmit={onSubmit}>
        <textarea
          rows={3}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder='e.g. Escalate case CS-10285 for sla_breach with justification "…"'
          spellCheck={false}
        />
        <button type="submit" className="primary" disabled={!canSend}>
          Send
        </button>
      </form>
    </section>
  );
}

async function answerWithApi(prompt, token) {
  const escalateIntent = parseEscalateIntent(prompt);
  if (escalateIntent) {
    if (!escalateIntent.reasonCode) {
      return (
        'Could not recognise the reason code. Use one of: sla_breach, business_impact, ' +
        'customer_request, executive_request, security_incident.'
      );
    }
    if (escalateIntent.justification.length < 10) {
      return 'Justification must be at least 10 characters.';
    }

    const getResult = await apiRequest(
      { method: 'GET', url: `/v1/cases/${escalateIntent.caseId}`, headers: authHeaders(token) },
      'case detail before escalate',
    );
    if (getResult.status === 404) {
      return `Case ${escalateIntent.caseId} was not found.`;
    }
    if (getResult.status !== 200) {
      return problemOrStatus('case detail before escalate', getResult, parseJsonBody(getResult.body));
    }
    const etag = headerValue(getResult.headers, 'etag');
    if (!etag) {
      return `Could not escalate ${escalateIntent.caseId}: GET succeeded but no ETag header was returned.`;
    }

    const result = await apiRequest(
      {
        method: 'POST',
        url: `/v1/cases/${escalateIntent.caseId}/escalate`,
        headers: {
          ...authHeaders(token),
          'Content-Type': 'application/json',
          'Idempotency-Key': crypto.randomUUID(),
          'If-Match': etag,
        },
        body: JSON.stringify({
          reason_code: escalateIntent.reasonCode,
          justification: escalateIntent.justification,
        }),
      },
      'escalate case',
    );
    const body = parseJsonBody(result.body);
    if (result.status === 200 && body?.status === 'escalated') {
      return (
        `Case ${escalateIntent.caseId} escalated (${escalateIntent.reasonCode}). ` +
        `Status is now ${body.status}.`
      );
    }
    if (result.status === 403) {
      return 'Escalate denied: this token needs the cases:escalate scope (try PERSONA=support).';
    }
    return problemOrStatus('escalate case', result, body);
  }

  const commentIntent = parseCommentIntent(prompt);
  if (commentIntent) {
    if (commentIntent.body === '') {
      return 'Include the comment text after the case ID, e.g. Add comment on CS-10262: your note here';
    }
    const headers = {
      ...authHeaders(token),
      'Content-Type': 'application/json',
      'Idempotency-Key': crypto.randomUUID(),
    };
    const result = await apiRequest(
      {
        method: 'POST',
        url: `/v1/cases/${commentIntent.caseId}/comments`,
        headers,
        body: JSON.stringify({ body: commentIntent.body }),
      },
      'add comment',
    );
    const body = parseJsonBody(result.body);
    if (result.status === 201 && body?.id) {
      return `Comment ${body.id} added to ${commentIntent.caseId} by ${body.author} at ${body.created_at}.`;
    }
    if (result.status === 403) {
      return 'Comment denied: this token needs the cases:write scope (try PERSONA=support).';
    }
    if (result.status === 404) {
      return `Case ${commentIntent.caseId} was not found.`;
    }
    return problemOrStatus('add comment', result, body);
  }

  const customerId = findMatch(prompt, /\bACC-\d{1,6}\b/i);
  if (customerId) {
    const result = await apiRequest(
      { method: 'GET', url: `/v1/customers/${customerId}`, headers: authHeaders(token) },
      'customer summary',
    );
    const body = parseJsonBody(result.body);
    if (result.status === 404) {
      return `Customer ${customerId} was not found.`;
    }
    if (result.status !== 200 || !body) {
      return problemOrStatus('customer summary', result, body);
    }
    return summarizeCustomer(body);
  }

  const searchIntent = parseCaseSearchIntent(prompt);
  if (searchIntent) {
    const query = new URLSearchParams();
    for (const priority of searchIntent.priorities) query.append('priority', priority);
    for (const tier of searchIntent.tiers) query.append('support_tier', tier);
    for (const status of searchIntent.statuses) query.append('status', status);
    if (searchIntent.openLongerThanHours != null) {
      query.append('opened_before', isoHoursAgo(searchIntent.openLongerThanHours));
    }
    if (searchIntent.renewalWithinDays != null) {
      query.append('renewal_from', todayIsoDate());
      query.append('renewal_to', isoDatePlusDays(searchIntent.renewalWithinDays));
    }
    query.append('sort', '-opened_at');
    query.append('limit', '50');

    const result = await apiRequest(
      { method: 'GET', url: `/v1/cases?${query.toString()}`, headers: authHeaders(token) },
      'case search',
    );
    const body = parseJsonBody(result.body);
    if (!body || !Array.isArray(body.data)) return briefHttp('case search', result);

    const filterBits = [];
    if (searchIntent.priorities.length) filterBits.push(searchIntent.priorities.join('/'));
    if (searchIntent.tiers.length) filterBits.push(`${searchIntent.tiers.join('/')} tier`);
    if (searchIntent.statuses.length) filterBits.push(`status=${searchIntent.statuses.join('|')}`);
    if (searchIntent.openLongerThanHours != null) {
      filterBits.push(`>${searchIntent.openLongerThanHours}h open`);
    }
    if (searchIntent.renewalWithinDays != null) {
      filterBits.push(`renewal ≤${searchIntent.renewalWithinDays}d`);
    }
    const filterLabel = filterBits.length ? filterBits.join(', ') : 'requested filters';

    if (body.data.length === 0) {
      return `No matching cases for ${filterLabel}.`;
    }

    const lines = body.data.map((row) => {
      const customer = row.customer?.name || 'Unknown customer';
      const accountId = row.account_id || '?';
      const tier = row.customer?.support_tier ? `, ${row.customer.support_tier}` : '';
      return `${row.id} - ${customer} (${accountId}${tier}) [${row.priority}/${row.status}]`;
    });
    return `Found ${body.data.length} matching case(s) (${filterLabel}):\n${lines.join('\n')}`;
  }

  const caseId = findMatch(prompt, /\bCS-\d{4,8}\b/i);
  if (caseId) {
    const result = await apiRequest(
      { method: 'GET', url: `/v1/cases/${caseId}`, headers: authHeaders(token) },
      'case detail',
    );
    const body = parseJsonBody(result.body);
    if (!body) return briefHttp('case detail', result);
    return summarizeCase(body);
  }

  return (
    "I can currently help with:\n" +
    "- customer IDs like ACC-007\n" +
    "- case IDs like CS-10262\n" +
    '- add a comment: "Add comment on CS-10262: your note"\n' +
    '- escalate: "Escalate case CS-10285 for sla_breach with justification \\"your note\\""\n' +
    '- case search: "all p2 silver closed cases", "all p2 cases with gold support tier",\n' +
    '  or "Platinum P1 cases open >48h with renewal in 30 days"'
  );
}

const REASON_CODES = [
  'sla_breach',
  'business_impact',
  'customer_request',
  'executive_request',
  'security_incident',
];

function parseEscalateIntent(prompt) {
  if (!/\bescalat/i.test(prompt)) return null;
  const caseMatch = prompt.match(/\bCS-\d{4,8}\b/i);
  if (!caseMatch) return null;

  const reasonMatch = prompt.match(
    /\b(sla[_\s-]?breach|business[_\s-]?impact|customer[_\s-]?request|executive[_\s-]?request|security[_\s-]?incident)\b/i,
  );
  const normalizedReason = reasonMatch
    ? reasonMatch[1].toLowerCase().replace(/[-\s]+/g, '_')
    : null;
  const reasonCode = REASON_CODES.includes(normalizedReason) ? normalizedReason : null;

  const justMatch =
    prompt.match(/\bwith(?:\s+the)?\s+justification\s*[:\-–]?\s*["'](.+?)["']\s*$/i) ||
    prompt.match(/\bjustification\s*[:\-–]?\s*["'](.+?)["']\s*$/i) ||
    prompt.match(/\bwith(?:\s+the)?\s+justification\s*[:\-–]?\s*(.+)$/i) ||
    prompt.match(/\bjustification\s*[:\-–]\s*(.+)$/i);

  return {
    caseId: caseMatch[0].toUpperCase(),
    reasonCode,
    justification: justMatch ? justMatch[1].trim().replace(/^["']|["']$/g, '') : '',
  };
}

function headerValue(headers, name) {
  const wanted = name.toLowerCase();
  for (const [key, value] of headers) {
    if (key.toLowerCase() === wanted) return value;
  }
  return null;
}

function parseCommentIntent(prompt) {
  const patterns = [
    /\badd(?:\s+a)?\s+comment\s+(?:on|to)\s+(?:case\s+)?(CS-\d{4,8})\s*[:\-–]\s*(.+)$/i,
    /\bcomment\s+on\s+(?:case\s+)?(CS-\d{4,8})\s*[:\-–]\s*(.+)$/i,
    /\badd(?:\s+a)?\s+comment\s+(?:on|to)\s+(?:case\s+)?(CS-\d{4,8})\s+(.+)$/i,
  ];
  for (const pattern of patterns) {
    const match = prompt.match(pattern);
    if (!match) continue;
    return {
      caseId: match[1].toUpperCase(),
      body: (match[2] || '').trim().replace(/^["']|["']$/g, ''),
    };
  }
  return null;
}

function problemOrStatus(label, response, body) {
  if (body && typeof body === 'object') {
    const title = body.title || body.detail || body.message;
    if (title) return `${label} failed (HTTP ${response.status}): ${title}`;
  }
  return briefHttp(label, response);
}

function authHeaders(token) {
  return {
    Accept: 'application/json, application/problem+json',
    Authorization: `Bearer ${token}`,
  };
}

async function apiRequest(request, label) {
  const response = await sendRequest(request);
  if (response.apiUnreachable) {
    throw new Error(`API is unreachable while requesting ${label}. Is \`make run\` still up?`);
  }
  return response;
}

function parseJsonBody(body) {
  if (typeof body !== 'string' || body.trim() === '') return null;
  try {
    return JSON.parse(body);
  } catch {
    return null;
  }
}

function summarizeCustomer(payload) {
  // GET /v1/customers/{id} returns { id, name, entitlement, usage, ... } (not nested under customer).
  const entitlement = payload.entitlement || {};
  const usage = payload.usage || null;
  const accountId = payload.id || payload.account_id || '?';
  const name = payload.name || payload.customer?.name || 'unknown';
  const lines = [
    `Customer ${accountId}: ${name}`,
    `Tier: ${entitlement.support_tier || payload.customer?.support_tier || 'unknown'}`,
    `Renewal: ${entitlement.renewal_date || payload.customer?.renewal_date || 'unknown'}` +
      (entitlement.days_to_renewal != null ? ` (${entitlement.days_to_renewal} days)` : ''),
  ];
  if (usage) {
    lines.push(
      `Usage month ${usage.month}: ${usage.api_calls} API calls, ${usage.active_users} active users, ${usage.protected_tb} TB`,
    );
  } else {
    lines.push('Usage: unavailable');
  }
  if (entitlement.arr_usd != null) {
    lines.push(`ARR: $${entitlement.arr_usd}`);
  }
  if (Array.isArray(payload.redacted_fields) && payload.redacted_fields.length > 0) {
    lines.push(`Redacted fields: ${payload.redacted_fields.join(', ')}`);
  }
  if (payload.degraded) {
    lines.push(`Degraded: ${(payload.degraded_reasons || []).join(', ') || 'true'}`);
  }
  return lines.join('\n');
}

function summarizeCase(payload) {
  const lines = [
    `Case ${payload.id} (${payload.account_id || '?'})`,
    `Priority: ${payload.priority || '?'}, status: ${payload.status || '?'}`,
    `Subject: ${payload.subject || '(none)'}`,
  ];
  const comments = Array.isArray(payload.comments) ? payload.comments : [];
  if (comments.length === 0) {
    lines.push('Comments: none');
  } else {
    const latest = comments[comments.length - 1];
    lines.push(
      `Comments: ${comments.length}, latest by ${latest.author} at ${latest.created_at || latest.at}`,
    );
  }
  return lines.join('\n');
}

function briefHttp(label, response) {
  return `${label} returned HTTP ${response.status} ${response.statusText}.`;
}

function findMatch(text, regex) {
  const match = text.match(regex);
  if (!match) return null;
  return match[0].toUpperCase().replace(/-(\d{1,2})\b/, (_, digits) => `-${digits.padStart(3, '0')}`);
}

function parseStatuses(lowered) {
  const statuses = [];
  if (/\bin[_\s-]?progress\b/.test(lowered)) statuses.push('in_progress');
  if (/\bescalated\b/.test(lowered)) statuses.push('escalated');
  if (/\bresolved\b/.test(lowered)) statuses.push('resolved');
  if (/\bclosed\b/.test(lowered)) statuses.push('closed');
  if (/\bunresolved\b/.test(lowered)) {
    for (const status of unresolvedStatuses) {
      if (!statuses.includes(status)) statuses.push(status);
    }
  }

  // "open >48h" / "open longer than …" is an age phrase, not status=open.
  const openUsedAsAge = /\bopen(?:ed)?\s*(?:>|longer|for\s+more|more\s+than|\d+\s*h)/.test(lowered);
  if (/\bopen\b/.test(lowered) && !openUsedAsAge && !statuses.includes('open')) {
    statuses.push('open');
  }
  return statuses;
}

function parseCaseSearchIntent(prompt) {
  const lowered = prompt.toLowerCase();
  const hasCasesWord = /\bcases?\b/.test(lowered);
  const tiers = ['platinum', 'gold', 'silver', 'bronze'].filter((tier) => lowered.includes(tier));
  const priorities = ['p1', 'p2', 'p3', 'p4']
    .filter((priority) => new RegExp(`\\b${priority}\\b`, 'i').test(lowered))
    .map((priority) => priority.toUpperCase());
  const statuses = parseStatuses(lowered);

  const hoursMatch =
    lowered.match(/>\s*(\d+)\s*h(?:ours?)?\b/) ||
    lowered.match(/\bopen(?:ed)?\s*(?:for\s+)?(?:more\s+than\s+)?(\d+)\s*h(?:ours?)?\b/) ||
    lowered.match(/\b(\d+)\s*h(?:ours?)?\b/);
  const daysMatch =
    lowered.match(/\brenewal(?:s)?\s*(?:in|within|next)?\s*(\d+)\s*d(?:ays?)?\b/) ||
    lowered.match(/\b(?:in|within|next)\s*(\d+)\s*d(?:ays?)?\b/);

  const looksLikeSearch =
    hasCasesWord &&
    (priorities.length > 0 ||
      tiers.length > 0 ||
      statuses.length > 0 ||
      /\brenewal\b/.test(lowered) ||
      hoursMatch != null ||
      daysMatch != null);
  if (!looksLikeSearch) return null;
  if (
    tiers.length === 0 &&
    priorities.length === 0 &&
    statuses.length === 0 &&
    !hoursMatch &&
    !daysMatch
  ) {
    return null;
  }

  const wantsAgeOrRenewal = hoursMatch != null || daysMatch != null || /\brenewal\b/.test(lowered);
  // Explicit status words always win. Otherwise age/renewal sample questions default to unresolved.
  let effectiveStatuses = statuses;
  if (effectiveStatuses.length === 0 && wantsAgeOrRenewal) {
    effectiveStatuses = [...unresolvedStatuses];
  }

  return {
    tiers,
    priorities,
    statuses: effectiveStatuses,
    openLongerThanHours: hoursMatch ? Number(hoursMatch[1]) : null,
    renewalWithinDays: daysMatch ? Number(daysMatch[1]) : null,
  };
}

function isoHoursAgo(hours) {
  const now = new Date();
  now.setHours(now.getHours() - hours);
  return now.toISOString().replace(/\.\d{3}Z$/, 'Z');
}

function todayIsoDate() {
  return new Date().toISOString().slice(0, 10);
}

function isoDatePlusDays(days) {
  const target = new Date();
  target.setDate(target.getDate() + days);
  return target.toISOString().slice(0, 10);
}
