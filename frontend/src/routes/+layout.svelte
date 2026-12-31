<script>
  import { base } from '#lib/base.js';
  import '#lib/theme.css';
  import { onMount } from 'svelte';
  import { page } from '$app/state';
  import { PRODUCT_NAME } from '#lib/product.js';
  import { shell } from '#lib/shell.svelte.js';
  import { session } from '#lib/session.svelte.js';
  import { ApiError, authStatus, getLicense, signOut } from '#lib/api.js';
  import Icon from '#lib/Icon.svelte';
  import License from '#lib/License.svelte';
  import SignInHelp from '#lib/SignInHelp.svelte';

  let { children } = $props();

  /** @type {{ status: string, version: string, build: string } | null} */
  let health = $state(null);
  let error = $state('');

  // The screens need the installer's sign-in (V1-MGR-06). The sign-in page itself always shows.
  onMount(async () => {
    if (page.url.pathname.startsWith(`${base}/signin`)) return;
    try {
      const status = await authStatus();
      if (session.status === 'unknown') session.status = status.signed_in ? 'in' : 'out';
    } catch (e) {
      // The manager cannot be reached: the health line below says so; the screens show their own error.
      if (!(e instanceof ApiError)) throw e;
      session.status = 'in';
    }
  });

  // The license agreement comes first once signed in (B9): until it is accepted, the screens show only it.
  /** @type {any} */
  let license = $state(null);
  let licenseChecked = $state(false);
  $effect(() => {
    if (session.status !== 'in' || page.url.pathname.startsWith(`${base}/signin`) || licenseChecked) return;
    getLicense()
      .then((l) => (license = l))
      .catch((e) => {
        // The manager cannot be reached: the screens below show their own error.
        if (!(e instanceof ApiError)) throw e;
      })
      .finally(() => (licenseChecked = true));
  });
  // A request refused because the agreement in force is not accepted (a new version, B14) checks it again.
  $effect(() => {
    if (!session.licenseStale) return;
    session.licenseStale = false;
    licenseChecked = false;
  });
  const needsLicense = $derived(license !== null && !license.accepted);

  let leaving = $state(false);
  async function leave() {
    leaving = true;
    try {
      await signOut();
    } catch {
      // Signed out already, or the manager is gone; either way this browser shows the sign-in screen.
    }
    leaving = false;
    shell.rail = undefined;
    shell.managing = false;
    session.status = 'out';
    license = null;
    licenseChecked = false;
  }

  onMount(async () => {
    try {
      const response = await fetch(`${base}/health`);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      health = await response.json();
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    }
  });

  const restoring = $derived(page.url.pathname.startsWith(`${base}/restore`));
  const standby = $derived(page.url.pathname.startsWith(`${base}/standby`));
  const signingIn = $derived(page.url.pathname.startsWith(`${base}/signin`));
  const signedOut = $derived(!signingIn && session.status === 'out');
</script>

<svelte:head>
  <title>{PRODUCT_NAME}</title>
</svelte:head>

<a class="skip" href="#content">{shell.managing ? 'Skip to the settings' : 'Skip to the installation'}</a>
<div class="shell">
  <aside class="card rail">
    <header class="brand">
      <!-- OpenPrintHQ's mark, as on the hub (openprinthq, frontend/static/favicon.svg). -->
      <svg class="tile" viewBox="0 0 64 64" fill="none" aria-hidden="true">
        <path
          d="M32 6 L54 18.5 V45.5 L32 58 L10 45.5 V18.5 Z"
          stroke="#8fd3ff"
          stroke-width="3"
          stroke-linejoin="round"
        />
        <rect x="20" y="39" width="24" height="5" rx="2" fill="#ffb38a" />
        <rect x="23" y="30.5" width="18" height="5" rx="2" fill="#8fd3ff" />
        <rect x="26" y="22" width="12" height="5" rx="2" fill="#8fd3ff" opacity="0.75" />
      </svg>
      <div>
        <h1>{PRODUCT_NAME}</h1>
        <p class="muted">
          {shell.managing ? "Your hub's installation settings" : 'Sets up the hub on this machine'}
        </p>
      </div>
    </header>
    <div class="rail-body scroll">
      {#if !signedOut && !signingIn}{@render shell.rail?.()}{/if}
    </div>
    <footer class="rail-foot">
      {#if health}
        <p class="chip ok" data-testid="health-status">
          <Icon name="dot" size={10} />Manager {health.status}, version {health.version}, {health.build} build
        </p>
      {:else if error}
        <p class="chip bad" data-testid="health-error" role="alert">
          <Icon name="alert" size={14} />Cannot reach the manager: {error}
        </p>
      {:else}
        <p class="muted">Checking the manager...</p>
      {/if}
      {#if session.status === 'in' && !signingIn}
        <div class="rail-actions">
          {#if restoring}
            <a class="btn secondary sm" href={`${base}/`}
              ><Icon name="back" size={14} />{shell.managing
                ? 'Back to the settings'
                : 'Back to the installation'}</a
            >
          {:else if !shell.managing && !standby}
            <a class="btn secondary sm" href={`${base}/restore`}
              ><Icon name="restore" size={14} />Restore from a backup</a
            >
          {/if}
          <button
            type="button"
            class="ghost sm"
            data-testid="signout-button"
            disabled={leaving}
            onclick={leave}><Icon name="signout" size={14} />Sign out</button
          >
        </div>
      {/if}
      <a class="muted" href="https://openprinthq.com/privacy" target="_blank" rel="noopener">Privacy policy</a
      >
    </footer>
  </aside>
  <main id="content" class="card main">
    {#if signedOut}
      <SignInHelp />
    {:else if signingIn}
      {@render children()}
    {:else if session.status === 'in' && !licenseChecked}
      <p class="muted" role="status">Checking the license agreement...</p>
    {:else if session.status === 'in' && needsLicense}
      <License {license} onaccepted={(l) => (license = l)} />
    {:else if session.status === 'in'}
      {@render children()}
    {:else}
      <p class="muted" role="status">Checking the sign-in...</p>
    {/if}
  </main>
</div>

<style>
  :global(body) {
    background: var(--page-gradient) fixed;
    background-color: var(--page);
  }
  .shell {
    box-sizing: border-box;
    min-height: 100vh;
    padding: 28px 36px;
    display: grid;
    grid-template-columns: 360px minmax(0, 1fr);
    gap: 24px;
  }
  .rail {
    gap: 16px;
    padding: 22px;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  .tile {
    flex: none;
    width: 40px;
    height: 40px;
  }
  h1 {
    font-family: var(--font-display);
    font-weight: 500;
    font-size: 22px;
    letter-spacing: -0.03em;
    line-height: 1.2;
  }
  .rail-body {
    flex: 1 1 auto;
    margin: 0 -4px;
    padding: 0 4px;
  }
  .rail-foot {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 10px;
  }
  .rail-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
  .rail-foot .chip {
    white-space: normal;
    font-size: 12px;
  }
  .main {
    gap: 18px;
    padding: 32px 36px;
  }
  .skip {
    position: absolute;
    left: -9999px;
    z-index: 10;
  }
  .skip:focus {
    left: 16px;
    top: 16px;
    background: var(--page);
    color: var(--text);
    padding: 8px 12px;
    border-radius: 10px;
  }
  /* On a desktop the page fits the window and only the cards' insides scroll. */
  @media (min-width: 1101px) {
    .shell {
      height: 100vh;
      overflow: hidden;
    }
  }
  @media (max-width: 1100px) {
    .shell {
      grid-template-columns: minmax(0, 1fr);
      padding: 16px;
      gap: 16px;
    }
    .rail-body {
      flex: none;
    }
  }
</style>
