// Turns an endpoint definition plus form values into an HTTP request description.
// Pure and free of browser APIs so it can be tested with `node --test`.

export function buildRequest(endpoint, values, { token = '', idempotencyKey = '' } = {}) {
  let path = endpoint.path;
  const query = new URLSearchParams();
  const headers = { Accept: 'application/json, application/problem+json' };
  const body = {};

  for (const field of endpoint.fields) {
    const value = (values[field.name] ?? '').trim();

    if (field.in === 'path') {
      if (value === '') {
        throw new Error(`${field.label} is required.`);
      }
      path = path.replace(`{${field.name}}`, encodeURIComponent(value));
      continue;
    }
    if (value === '') continue;

    if (field.in === 'query') {
      // A multi-value field is sent as a repeated parameter: status=open&status=escalated.
      const items = field.multiple ? value.split(',').map((item) => item.trim()) : [value];
      for (const item of items) {
        if (item !== '') query.append(field.name, item);
      }
    } else if (field.in === 'header') headers[field.name] = value;
    else if (field.in === 'body') body[field.name] = value;
  }

  if (token.trim() !== '') {
    headers.Authorization = `Bearer ${token.trim()}`;
  }

  const request = { method: endpoint.method, headers };
  const queryString = query.toString();
  request.url = queryString === '' ? path : `${path}?${queryString}`;

  if (endpoint.method !== 'GET') {
    // The body is sent even when every body field is empty, so that the API's
    // own validation of missing fields can be exercised.
    headers['Content-Type'] = 'application/json';
    request.body = JSON.stringify(body);
    if (idempotencyKey.trim() !== '') {
      headers['Idempotency-Key'] = idempotencyKey.trim();
    }
  }

  return request;
}
