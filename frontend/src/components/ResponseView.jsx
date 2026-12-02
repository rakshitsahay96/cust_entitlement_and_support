export default function ResponseView({ result }) {
  if (result.phase === 'idle') return null;

  const { request, response, message } = result;

  return (
    <div className="response" aria-live="polite">
      {request && (
        <p className="endpoint-line">
          <span className="method">{request.method}</span> <code>{request.url}</code>
        </p>
      )}

      {result.phase === 'sending' && <p className="muted">Waiting for the response…</p>}

      {result.phase === 'failed' && <p className="notice notice-error">{message}</p>}

      {result.phase === 'done' && response.apiUnreachable && (
        <p className="notice notice-error">
          The API did not answer. Start it with <code>make run</code> and send the request again.
        </p>
      )}

      {result.phase === 'done' && !response.apiUnreachable && (
        <>
          <p className="status-line">
            <span className={`status ${statusClass(response.status)}`}>
              {response.status} {response.statusText}
            </span>
            <span className="muted">{response.durationMs} ms</span>
          </p>

          <details>
            <summary>Response headers ({response.headers.length})</summary>
            <table className="headers">
              <tbody>
                {response.headers.map(([name, value]) => (
                  <tr key={name}>
                    <th scope="row">{name}</th>
                    <td>{value}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>

          {response.body === '' ? (
            <p className="muted">Empty response body.</p>
          ) : (
            <pre className="body">{response.body}</pre>
          )}
        </>
      )}
    </div>
  );
}

function statusClass(status) {
  if (status >= 500) return 'status-server-error';
  if (status >= 400) return 'status-client-error';
  return 'status-ok';
}
