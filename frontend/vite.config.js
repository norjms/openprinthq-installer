import { sveltekit } from '@sveltejs/kit/vite';
import adapter from '@sveltejs/adapter-static';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';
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
  plugins: [
    toManage(),
    sveltekit({
      preprocess: vitePreprocess(),
      adapter: adapter({ fallback: '200.html' }),
      // The installer's screens are under /manage, on its own port and under the hub's name (B45).
      paths: { base: '/manage', relative: false },
    }),
  ],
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
