import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vite';

// In development the UI calls the manager through this proxy, so the browser only ever talks to one origin.
const backend = process.env.AHI_BACKEND_URL ?? 'http://localhost:18367';

export default defineConfig({
  plugins: [sveltekit()],
  server: {
    host: true,
    port: 5173,
    strictPort: true,
    allowedHosts: ['web', 'localhost', '127.0.0.1'],
    proxy: {
      '/health': backend,
      '/api': backend,
    },
  },
});
