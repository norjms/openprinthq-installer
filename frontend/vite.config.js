import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vite';

// In development the UI calls the manager through this proxy, so the browser only ever talks to one origin.
const backend = process.env.AHI_BACKEND_URL ?? 'http://localhost:18367';

/**
 * The screens are under /manage (B45), as the manager serves them; a page opened at the root goes there, as
 * the manager sends it, so a link to / or /signin works in development too.
 * @returns {import('vite').Plugin}
 */
const toManage = () => ({
  name: 'openprinthq-manage-redirect',
  configureServer(server) {
    server.middlewares.use((req, res, next) => {
      const url = req.url ?? '/';
      const page = (req.headers.accept ?? '').includes('text/html');
      if (req.method === 'GET' && page && !url.startsWith('/manage') && !url.startsWith('/@')) {
        res.statusCode = 307;
        res.setHeader('Location', `/manage${url === '/' ? '/' : url}`);
        res.end();
        return;
      }
      next();
    });
  },
});

export default defineConfig({
  plugins: [toManage(), sveltekit()],
  server: {
    host: true,
    port: 5173,
    strictPort: true,
    allowedHosts: ['web', 'localhost', '127.0.0.1'],
    proxy: {
      '/manage/health': backend,
      '/manage/api': backend,
      '/health': backend,
      '/api': backend,
    },
  },
});
