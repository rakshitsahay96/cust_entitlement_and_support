import { useEffect, useState } from 'react';

import { checkHealth } from '../api.js';

const POLL_INTERVAL_MS = 5000;

const LABELS = {
  checking: 'Checking API…',
  up: 'API up',
  down: 'API not reachable',
};

export default function HealthBadge() {
  const [state, setState] = useState('checking');

  useEffect(() => {
    const controller = new AbortController();

    async function poll() {
      const healthy = await checkHealth(controller.signal);
      if (!controller.signal.aborted) setState(healthy ? 'up' : 'down');
    }

    poll();
    const timer = setInterval(poll, POLL_INTERVAL_MS);
    return () => {
      controller.abort();
      clearInterval(timer);
    };
  }, []);

  return (
    <span className={`health health-${state}`} role="status">
      {LABELS[state]}
    </span>
  );
}
