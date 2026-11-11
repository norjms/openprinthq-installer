<script>
  // The sign-in link lands here (V1-MGR-06). The one-time code is in the address after #, so it never
  // reaches the server's access log; it is taken out of the address at once, then spent.
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { ApiError, signIn } from '$lib/api.js';
  import { session } from '$lib/session.svelte.js';
  import SignInHelp from '$lib/SignInHelp.svelte';

  /** @type {{ code: string, message: string, check?: string[], detail?: string } | null} */
  let error = $state(null);
  let busy = $state(true);

  const MISSING = {
    code: 'AUTH_CODE_INVALID',
    message: 'That sign-in link does not work. Each link works once, within 24 hours.',
    check: [
      'Make a new link on the host: docker exec artisanhub-manager python -m manager signin-link, or with the compiled image docker exec artisanhub-manager /app/artisanhub-manager signin-link.',
      'Copy the whole link, including everything after the # sign.',
    ],
    detail: 'the link has no code after #',
  };

  onMount(async () => {
    const code = decodeURIComponent(window.location.hash.replace(/^#/, '')).trim();
    history.replaceState(history.state, '', window.location.pathname);
    if (!code) {
      error = MISSING;
      busy = false;
      return;
    }
    try {
      await signIn(code);
      session.status = 'in';
      await goto('/', { replaceState: true });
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
