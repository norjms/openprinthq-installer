import adapter from '@sveltejs/adapter-static';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

/** @type {import('@sveltejs/kit').Config} */
const config = {
  preprocess: vitePreprocess(),
  kit: {
    adapter: adapter({ fallback: '200.html' }),
    // The installer's screens are under /manage, on its own port and under the hub's name (B45).
    paths: { base: '/manage', relative: false },
  },
};

export default config;
