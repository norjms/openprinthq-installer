<script>
  import { base } from '$app/paths';
  // The sign-in link lands here (V1-MGR-06). The one-time code is in the address after #, so it never
  // reaches the server's access log; it is taken out of the address at once, then spent.
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { ApiError, authStatus, signIn } from '$lib/api.js';
  import { session } from '$lib/session.svelte.js';
  import SignInHelp from '$lib/SignInHelp.svelte';

  /** @type {{ code: string, message: string, check?: string[], detail?: string } | null} */
  let error = $state(null);
  let busy = $state(true);

  const MISSING = {
    code: 'AUTH_CODE_INVALID',
    message: 'That sign-in link does not work. Each link works once, within 24 hours.',
    check: [
      'Copy the whole link, including everything after the # sign.',
      'Use the newest link: a new one cancels the ones before it. Make one on the host with sudo docker exec artisanhub-manager /app/artisanhub-manager signin-link (python -m manager signin-link in the source image).',
    ],
    detail: 'the link has no code after #',
  };

  onMount(async () => {
    const code = decodeURIComponent(window.location.hash.replace(/^#/, '')).trim();
    history.replaceState(history.state, '', window.location.pathname);
    // A browser already signed in goes straight to the installer, and the link is not spent (B5): opening a
    // used link again, from history or a second tab, is no reason to show an error.
    try {
      if ((await authStatus()).signed_in) {
        session.status = 'in';
        await goto(`${base}/`, { replaceState: true });
        return;
      }
    } catch {
      // Not answered: carry on and try the link.
    }
    if (!code) {
      error = MISSING;
      busy = false;
      return;
    }
    try {
      await signIn(code);
      session.status = 'in';
      await goto(`${base}/`, { replaceState: true });
    } catch (e) {
      error = e instanceof ApiError ? e.error : MISSING;
      busy = false;
    }
  });
</script>

{#if busy}
  <p class="muted" role="status" data-testid="signin-busy">Signing in...</p>
{:else}
  <SignInHelp {error} />
{/if}
