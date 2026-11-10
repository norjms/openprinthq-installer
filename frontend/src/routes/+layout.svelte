<script>
  import { onMount } from 'svelte';
  import { PRODUCT_NAME } from '$lib/product.js';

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
</script>

<svelte:head>
  <title>{PRODUCT_NAME}</title>
</svelte:head>

<a class="skip" href="#content">Skip to the installation</a>
<header>
  <h1>{PRODUCT_NAME}</h1>
  {#if health}
    <p data-testid="health-status">
      Manager {health.status}, version {health.version}, {health.build} build
    </p>
  {:else if error}
    <p data-testid="health-error" role="alert">Cannot reach the manager: {error}</p>
  {:else}
    <p>Checking the manager...</p>
  {/if}
</header>
<main id="content">
  {@render children()}
</main>

<style>
  :global(:root) {
    --text: #1d232a;
    --muted: #4d5966;
    --line: #c9d1d9;
    --card: #ffffff;
    --page: #f5f7f9;
    --accent: #0b5cad;
    --good: #1a6b35;
    --good-bg: #e3f4e8;
    --bad: #a3221b;
    --bad-bg: #fbe9e7;
    --warn: #8a5a00;
    --warn-bg: #fff4dc;
    --muted-bg: #eceff2;
  }
  :global(body) {
    margin: 0;
    font-family: system-ui, sans-serif;
    color: var(--text);
    background: var(--page);
    line-height: 1.5;
  }
  :global(a) {
    color: var(--accent);
  }
  :global(button) {
    font: inherit;
    padding: 0.45rem 1rem;
    margin: 0.5rem 0.5rem 0.5rem 0;
    border-radius: 4px;
    border: 1px solid var(--accent);
    background: var(--accent);
    color: #fff;
    cursor: pointer;
  }
  :global(button.secondary),
  :global(button.link) {
    background: transparent;
    color: var(--accent);
  }
  :global(button.link) {
    border: none;
    padding: 0;
    margin: 0;
    text-decoration: underline;
  }
  :global(button:disabled) {
    opacity: 0.55;
    cursor: not-allowed;
  }
  :global(:focus-visible) {
    outline: 3px solid var(--accent);
    outline-offset: 2px;
  }
  :global(input[type='text']),
  :global(input[type='url']),
  :global(input[type='password']),
  :global(input:not([type])) {
    font: inherit;
    display: block;
    width: 100%;
    max-width: 32rem;
    box-sizing: border-box;
    padding: 0.4rem 0.5rem;
    border: 1px solid var(--muted);
    border-radius: 4px;
  }
  :global(fieldset) {
    border: 1px solid var(--line);
    border-radius: 6px;
    margin: 1rem 0;
    padding: 0.75rem 1rem;
  }
  :global(.field) {
    margin: 0.75rem 0;
  }
  :global(.help) {
    font-size: 0.9rem;
    color: var(--muted);
    margin: 0.25rem 0;
  }
  :global(.status) {
    font-size: 0.85rem;
    padding: 0.1rem 0.5rem;
    border-radius: 999px;
    background: var(--muted-bg);
  }
  :global(.status.passed),
  :global(.status.done) {
    background: var(--good-bg);
  }
  :global(.status.failed) {
    background: var(--bad-bg);
  }
  :global(ol.stages) {
    list-style: none;
    display: flex;
    flex-wrap: wrap;
    gap: 0.25rem 1rem;
    padding: 0;
    margin: 0 0 1rem;
    font-size: 0.95rem;
  }
  :global(ol.stages li[aria-current='step']) {
    font-weight: 700;
  }
  :global(ol.stages li.done) {
    color: var(--good);
  }
  header,
  main {
    max-width: 48rem;
    margin: 0 auto;
    padding: 0 1rem;
  }
  header p {
    color: var(--muted);
    margin-top: 0;
  }
  .skip {
    position: absolute;
    left: -9999px;
  }
  .skip:focus {
    left: 1rem;
    top: 1rem;
    background: var(--card);
    padding: 0.5rem;
  }
</style>
