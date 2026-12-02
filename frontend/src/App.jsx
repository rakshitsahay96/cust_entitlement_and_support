import { useState } from 'react';

import EndpointPanel from './components/EndpointPanel.jsx';
import HealthBadge from './components/HealthBadge.jsx';
import SupportCopilot from './components/SupportCopilot.jsx';
import { endpoints } from './endpoints.js';

export default function App() {
  // Held in memory only: the token is gone on reload and never written to storage.
  const [token, setToken] = useState('');
  const [activeId, setActiveId] = useState(endpoints[0].id);

  return (
    <div className="app">
      <header className="app-header">
        <h1>Entitlement &amp; Support API console</h1>
        <HealthBadge />
      </header>

      <label className="field token-field">
        <span>
          Bearer token: paste the output of <code>make -s token PERSONA=support</code> (or finance,
          readonly, integration)
        </span>
        <input
          type="password"
          value={token}
          onChange={(event) => setToken(event.target.value)}
          placeholder="Leave empty to call without a token"
          autoComplete="off"
          spellCheck={false}
        />
      </label>

      <SupportCopilot token={token} />

      <div className="tabs" role="tablist">
        {endpoints.map((endpoint) => (
          <button
            key={endpoint.id}
            type="button"
            role="tab"
            id={`tab-${endpoint.id}`}
            aria-selected={endpoint.id === activeId}
            aria-controls={`panel-${endpoint.id}`}
            onClick={() => setActiveId(endpoint.id)}
          >
            {endpoint.title}
          </button>
        ))}
      </div>

      {/* Every panel stays mounted so its inputs and last response survive tab switches. */}
      {endpoints.map((endpoint) => (
        <EndpointPanel
          key={endpoint.id}
          endpoint={endpoint}
          token={token}
          hidden={endpoint.id !== activeId}
        />
      ))}
    </div>
  );
}
