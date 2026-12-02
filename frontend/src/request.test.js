import assert from 'node:assert/strict';
import { test } from 'node:test';

import { endpoints } from './endpoints.js';
import { buildRequest } from './request.js';

const byId = (id) => endpoints.find((endpoint) => endpoint.id === id);

test('path parameters are substituted and URL-encoded', () => {
  const request = buildRequest(byId('customer'), { customer_id: 'ACC 007/x' });

  assert.equal(request.method, 'GET');
  assert.equal(request.url, '/v1/customers/ACC%20007%2Fx');
});

test('an empty path parameter is rejected before any request is made', () => {
  assert.throws(() => buildRequest(byId('customer'), { customer_id: '  ' }), /Customer ID is required/);
});

test('empty query fields are omitted and filled ones are sent', () => {
  const request = buildRequest(byId('cases'), {
    priority: 'P1',
    status: '',
    support_tier: 'platinum',
    renewal_to: ' 2027-02-25 ',
  });

  assert.equal(request.url, '/v1/cases?priority=P1&support_tier=platinum&renewal_to=2027-02-25');
});

test('a multi-value field is sent as a repeated parameter', () => {
  const request = buildRequest(byId('cases'), { status: 'open, in_progress,,escalated' });

  assert.equal(request.url, '/v1/cases?status=open&status=in_progress&status=escalated');
});

test('a search with no filters has no query string', () => {
  assert.equal(buildRequest(byId('cases'), {}).url, '/v1/cases');
});

test('GET requests carry no body, content type or idempotency key', () => {
  const request = buildRequest(byId('cases'), {}, { idempotencyKey: 'key-1' });

  assert.equal(request.body, undefined);
  assert.equal(request.headers['Content-Type'], undefined);
  assert.equal(request.headers['Idempotency-Key'], undefined);
});

test('a GET can carry a conditional header', () => {
  const request = buildRequest(byId('case'), { case_id: 'CS-10231', 'If-None-Match': '"abc"' });

  assert.equal(request.url, '/v1/cases/CS-10231');
  assert.equal(request.headers['If-None-Match'], '"abc"');
});

test('POST requests send body fields as JSON with the idempotency key', () => {
  const request = buildRequest(
    byId('comment'),
    { case_id: 'CS-10231', body: 'Investigating' },
    { idempotencyKey: 'key-1' },
  );

  assert.equal(request.method, 'POST');
  assert.equal(request.url, '/v1/cases/CS-10231/comments');
  assert.deepEqual(JSON.parse(request.body), { body: 'Investigating' });
  assert.equal(request.headers['Content-Type'], 'application/json');
  assert.equal(request.headers['Idempotency-Key'], 'key-1');
});

test('POST with empty body fields still sends an empty JSON object', () => {
  const request = buildRequest(byId('comment'), { case_id: 'CS-10231', body: '' });

  assert.equal(request.body, '{}');
  assert.equal(request.headers['Idempotency-Key'], undefined);
});

test('header fields are sent as headers, not in the body', () => {
  const request = buildRequest(byId('escalate'), {
    case_id: 'CS-10231',
    reason_code: 'sla_breach',
    justification: 'P1 open beyond the SLA.',
    'If-Match': '"v3"',
  });

  assert.equal(request.headers['If-Match'], '"v3"');
  assert.deepEqual(JSON.parse(request.body), {
    reason_code: 'sla_breach',
    justification: 'P1 open beyond the SLA.',
  });
});

test('the bearer token is sent only when one is provided', () => {
  const withToken = buildRequest(byId('customer'), { customer_id: 'ACC-007' }, { token: ' abc.def.ghi ' });
  const withoutToken = buildRequest(byId('customer'), { customer_id: 'ACC-007' }, { token: '' });

  assert.equal(withToken.headers.Authorization, 'Bearer abc.def.ghi');
  assert.equal(withoutToken.headers.Authorization, undefined);
});
