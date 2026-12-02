// Sends requests through the dev server proxy (see vite.config.js).

const API_PREFIX = '/api';

export async function sendRequest(request) {
  const startedAt = performance.now();
  const response = await fetch(API_PREFIX + request.url, {
    method: request.method,
    headers: request.headers,
    body: request.body,
    // Keep the browser cache out of the way so ETag behaviour seen here is the API's.
    cache: 'no-store',
  });
  const text = await response.text();

  return {
    status: response.status,
    statusText: response.statusText,
    durationMs: Math.round(performance.now() - startedAt),
    headers: [...response.headers.entries()],
    // Set by the dev proxy when it could not reach the API at all.
    apiUnreachable: response.headers.has('x-dev-proxy-error'),
    body: formatBody(text),
  };
}

export async function checkHealth(signal) {
  try {
    const response = await fetch(`${API_PREFIX}/healthz`, { signal, cache: 'no-store' });
    if (!response.ok) return false;
    return (await response.json()).status === 'ok';
  } catch {
    return false;
  }
}

function formatBody(text) {
  if (text === '') return '';
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}
