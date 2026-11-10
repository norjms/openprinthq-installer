<script>
  import '$lib/theme.css';
  import { onMount } from 'svelte';
  import { page } from '$app/state';
  import { PRODUCT_NAME } from '$lib/product.js';
  import { shell } from '$lib/shell.svelte.js';
  import Icon from '$lib/Icon.svelte';

  let { children } = $props();

  /** @type {{ status: string, version: string, build: string } | null} */
  let health = $state(null);
  let error = $state('');

  onMount(async () => {
    try {
      const response = await fetch('/health');
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      health = await response.json();
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    }
  });

  const restoring = $derived(page.url.pathname.startsWith('/restore'));
</script>

<svelte:head>
  <title>{PRODUCT_NAME}</title>
</svelte:head>

<a class="skip" href="#content">Skip to the installation</a>
<div class="shell">
  <aside class="card rail">
    <header class="brand">
      <span class="tile" aria-hidden="true">AH</span>
      <div>
        <h1>{PRODUCT_NAME}</h1>
        <p class="muted">Sets up the hub on this machine</p>
      </div>
    </header>
    <div class="rail-body scroll">
      {@render shell.rail?.()}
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
      {#if restoring}
        <a class="btn secondary sm" href="/"><Icon name="back" size={14} />Back to the installation</a>
      {:else}
        <a class="btn secondary sm" href="/restore"><Icon name="restore" size={14} />Restore from a backup</a>
      {/if}
    </footer>
  </aside>
  <main id="content" class="card main">
    {@render children()}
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
    border-radius: 13px;
    display: grid;
    place-items: center;
    font-weight: 600;
    font-size: 15px;
    background: var(--accent);
    color: var(--on-accent);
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
