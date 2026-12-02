// The endpoints the console can call. Each panel in the UI is rendered from one entry.
// Names, enum values and headers follow openapi.yaml; update this file if the contract changes.
//
// Field `in` is where the value goes: 'path', 'query', 'header' or 'body'.
// A query field with `multiple: true` takes comma-separated values and is sent
// as a repeated parameter (status=open&status=escalated).
// Only path fields are required in the form. Everything else can be left empty or
// set to an invalid value on purpose, to see how the API validates it.

const ESCALATION_REASONS = [
  'sla_breach',
  'business_impact',
  'customer_request',
  'executive_request',
  'security_incident',
];

export const endpoints = [
  {
    id: 'customer',
    title: 'Customer summary',
    method: 'GET',
    path: '/v1/customers/{customer_id}',
    description:
      'Entitlement and usage for one customer. ARR appears only with a token that has finance:read.',
    fields: [{ name: 'customer_id', in: 'path', label: 'Customer ID', placeholder: 'ACC-007' }],
  },
  {
    id: 'cases',
    title: 'Search cases',
    method: 'GET',
    path: '/v1/cases',
    description: 'Filter, sort and page through cases. Empty filters are not sent.',
    fields: [
      { name: 'priority', in: 'query', label: 'Priority', placeholder: 'P1,P2', multiple: true },
      {
        name: 'status',
        in: 'query',
        label: 'Status',
        placeholder: 'open,in_progress,escalated',
        multiple: true,
      },
      { name: 'account_id', in: 'query', label: 'Account ID', placeholder: 'ACC-007' },
      {
        name: 'support_tier',
        in: 'query',
        label: 'Support tier',
        placeholder: 'platinum,gold',
        multiple: true,
      },
      {
        name: 'opened_before',
        in: 'query',
        label: 'Opened before (date-time)',
        placeholder: '2026-11-25T12:00:00Z',
      },
      {
        name: 'opened_after',
        in: 'query',
        label: 'Opened after (date-time)',
        placeholder: '2026-11-01T00:00:00Z',
      },
      { name: 'renewal_from', in: 'query', label: 'Renewal from (date)', placeholder: '2026-11-27' },
      { name: 'renewal_to', in: 'query', label: 'Renewal to (date)', placeholder: '2027-02-25' },
      {
        name: 'sort',
        in: 'query',
        label: 'Sort',
        options: ['opened_at', '-opened_at', 'priority', '-priority'],
      },
      { name: 'limit', in: 'query', label: 'Page size', placeholder: '20' },
      { name: 'cursor', in: 'query', label: 'Cursor', placeholder: 'page.next_cursor of the previous page' },
    ],
  },
  {
    id: 'case',
    title: 'Get case',
    method: 'GET',
    path: '/v1/cases/{case_id}',
    description:
      'One case with its comments. The ETag response header is what Escalate needs in If-Match.',
    fields: [
      { name: 'case_id', in: 'path', label: 'Case ID', placeholder: 'CS-10231' },
      {
        name: 'If-None-Match',
        in: 'header',
        label: 'If-None-Match (optional ETag)',
        placeholder: '"f02ef36e62f1d896"',
      },
    ],
  },
  {
    id: 'comment',
    title: 'Add comment',
    method: 'POST',
    path: '/v1/cases/{case_id}/comments',
    description: 'Add a comment to a case. Resend with the same idempotency key to test replay.',
    idempotent: true,
    fields: [
      { name: 'case_id', in: 'path', label: 'Case ID', placeholder: 'CS-10231' },
      { name: 'body', in: 'body', label: 'Comment', multiline: true },
    ],
  },
  {
    id: 'escalate',
    title: 'Escalate case',
    method: 'POST',
    path: '/v1/cases/{case_id}/escalate',
    description:
      'Escalate a case. Needs the case ETag in If-Match, and is subject to the escalation rules.',
    idempotent: true,
    fields: [
      { name: 'case_id', in: 'path', label: 'Case ID', placeholder: 'CS-10231' },
      { name: 'reason_code', in: 'body', label: 'Reason code', options: ESCALATION_REASONS },
      { name: 'justification', in: 'body', label: 'Justification (10+ characters)', multiline: true },
      {
        name: 'If-Match',
        in: 'header',
        label: 'If-Match (ETag from Get case)',
        placeholder: '"f02ef36e62f1d896"',
      },
    ],
  },
];
