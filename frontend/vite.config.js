import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

const apiTarget = process.env.API_TARGET ?? 'http://127.0.0.1:8000';

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    // The browser calls /api/* on this dev server, which forwards to the API.
    // Same-origin requests mean the API needs no CORS configuration.
    proxy: {
      '/api': {
        target: apiTarget,
        rewrite: (path) => path.replace(/^\/api/, ''),
        configure: (proxy) => {
          // Without this, an unreachable API shows up as a bare 500 that looks
          // like an API error. The header lets the UI tell the two apart.
          proxy.on('error', (error, _request, response) => {
            if (!response || !('writeHead' in response) || response.headersSent) return;
            response.writeHead(502, {
              'Content-Type': 'application/json',
              'X-Dev-Proxy-Error': '1',
            });
            response.end(
              JSON.stringify({
                error: 'api_unreachable',
                target: apiTarget,
                detail: error.code ?? error.message,
              }),
            );
          });
        },
      },
    },
  },
});
