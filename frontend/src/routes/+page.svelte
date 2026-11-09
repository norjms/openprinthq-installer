<script>
  import { onMount } from 'svelte';
  import { PRODUCT_NAME } from '$lib/product.js';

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

<main>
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
</main>

<style>
  main {
    font-family: system-ui, sans-serif;
    max-width: 40rem;
    margin: 3rem auto;
    padding: 0 1rem;
  }
</style>
