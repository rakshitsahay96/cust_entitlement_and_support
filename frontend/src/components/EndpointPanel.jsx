import { useState } from 'react';

import { sendRequest } from '../api.js';
import { buildRequest } from '../request.js';
import ResponseView from './ResponseView.jsx';

export default function EndpointPanel({ endpoint, token, hidden }) {
  const [values, setValues] = useState({});
  const [idempotencyKey, setIdempotencyKey] = useState(() =>
    endpoint.idempotent ? crypto.randomUUID() : '',
  );
  // { phase: 'idle' | 'sending' | 'done' | 'failed', request?, response?, message? }
  const [result, setResult] = useState({ phase: 'idle' });

  function setValue(name, value) {
    setValues((current) => ({ ...current, [name]: value }));
  }

  async function handleSubmit(event) {
    event.preventDefault();

    let request;
    try {
      request = buildRequest(endpoint, values, { token, idempotencyKey });
    } catch (error) {
      setResult({ phase: 'failed', message: error.message });
      return;
    }

    setResult({ phase: 'sending', request });
    try {
      const response = await sendRequest(request);
      setResult({ phase: 'done', request, response });
    } catch (error) {
      setResult({ phase: 'failed', request, message: `Request could not be sent: ${error.message}` });
    }
  }

  return (
    <section
      className="panel"
      role="tabpanel"
      id={`panel-${endpoint.id}`}
      aria-labelledby={`tab-${endpoint.id}`}
      hidden={hidden}
    >
      <p className="endpoint-line">
        <span className="method">{endpoint.method}</span> <code>{endpoint.path}</code>
      </p>
      <p className="description">{endpoint.description}</p>

      <form onSubmit={handleSubmit}>
        <div className="fields">
          {endpoint.fields.map((field) => (
            <Field
              key={field.name}
              field={field}
              value={values[field.name] ?? ''}
              onChange={(value) => setValue(field.name, value)}
            />
          ))}

          {endpoint.idempotent && (
            // Not a wrapping <label>: the button would become part of the input's name.
            <div className="field field-wide">
              <label htmlFor={`${endpoint.id}-idempotency-key`}>
                Idempotency-Key (keep it to replay the same request)
              </label>
              <div className="inline">
                <input
                  id={`${endpoint.id}-idempotency-key`}
                  type="text"
                  value={idempotencyKey}
                  onChange={(event) => setIdempotencyKey(event.target.value)}
                  spellCheck={false}
                />
                <button type="button" onClick={() => setIdempotencyKey(crypto.randomUUID())}>
                  New key
                </button>
              </div>
            </div>
          )}
        </div>

        <button type="submit" className="primary" disabled={result.phase === 'sending'}>
          {result.phase === 'sending' ? 'Sending…' : 'Send request'}
        </button>
      </form>

      <ResponseView result={result} />
    </section>
  );
}

function Field({ field, value, onChange }) {
  const handleChange = (event) => onChange(event.target.value);
  const className = field.multiline || field.in === 'header' ? 'field field-wide' : 'field';

  let control;
  if (field.options) {
    control = (
      <select value={value} onChange={handleChange}>
        <option value="">Any</option>
        {field.options.map((option) => (
          <option key={option} value={option}>
            {option}
          </option>
        ))}
      </select>
    );
  } else if (field.multiline) {
    control = <textarea rows={3} value={value} onChange={handleChange} />;
  } else {
    control = (
      <input
        type="text"
        value={value}
        onChange={handleChange}
        placeholder={field.placeholder}
        required={field.in === 'path'}
        spellCheck={false}
      />
    );
  }

  return (
    <label className={className}>
      <span>{field.label}</span>
      {control}
    </label>
  );
}
