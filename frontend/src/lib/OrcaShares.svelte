<script>
  // Shared folders of OrcaSlicer in the browser on the summary (V2-ORCA-12). The hub keeps the folders and who
  // may use them; here is the one place their files are removed, for good, after typing the folder's name. Only
  // folders the hub marked for removal, or that it no longer knows, can be removed.
  import { onMount } from 'svelte';
  import ErrorBox from './ErrorBox.svelte';
  import { ApiError } from './api.js';

  /**
   * @type {{
   *   busy: boolean,
   *   call: (method: string, path: string, body?: unknown) => Promise<any>,
   * }}
   */
  let { busy, call } = $props();

  /** @type {{ shares: any[], error: any } | null} */
  let view = $state(null);
  /** @type {any} */
  let error = $state(null);
  /** @type {Record<string, string>} */
  let typed = $state({});
  let working = $state('');

  const removable = $derived((view?.shares ?? []).filter((s) => s.deleting && (s.files || s.known)));
  const inUse = $derived((view?.shares ?? []).filter((s) => !s.deleting).length);

  async function load() {
    try {
      view = await call('GET', '/orcaslicer/shares');
      error = null;
    } catch (e) {
      error = e instanceof ApiError ? e.error : { code: 'INTERNAL_ERROR', message: String(e) };
    }
  }

  /** @param {any} s */
  async function remove(s) {
    working = s.slug;
    try {
      view = await call('POST', `/orcaslicer/shares/${encodeURIComponent(s.slug)}/remove`, {
        name: typed[s.slug] ?? '',
      });
      error = null;
      typed[s.slug] = '';
    } catch (e) {
      error = e instanceof ApiError ? e.error : { code: 'INTERNAL_ERROR', message: String(e) };
    }
    working = '';
  }

  onMount(load);
</script>

<section class="panel stack-sm" aria-labelledby="orca-shares-title" data-testid="orca-shares">
  <h3 class="panel-title" id="orca-shares-title">Shared folders</h3>
  <p class="body-2">
    You add shared folders and choose who uses them on the hub's People page. Removing one there keeps its
    files until you remove them here.
  </p>
  {#if error}<ErrorBox {error} />{/if}
  {#if view?.error}<ErrorBox error={view.error} kind="warning" />{/if}
  {#if view}
    <p data-testid="orca-shares-now">
      {inUse === 0
        ? 'No shared folders in use.'
        : inUse === 1
          ? '1 shared folder in use.'
          : `${inUse} shared folders in use.`}
    </p>
    {#each removable as s (s.slug)}
      <form
        class="stack-sm"
        data-testid="orca-share-remove"
        onsubmit={(e) => {
          e.preventDefault();
          remove(s);
        }}
      >
        <p>
          <strong>{s.name}</strong>
          {#if !s.files}: its files are already gone; removing it tells the hub.
          {:else if s.known}: removed on the hub. Its files are still here.
          {:else}: the hub no longer lists it. Its files are still here.{/if}
        </p>
        <label for="share-{s.slug}">Type {s.name} to remove its files for good</label>
        <div class="actions">
          <input id="share-{s.slug}" autocomplete="off" bind:value={typed[s.slug]} />
          <button
            type="submit"
            class="danger sm"
            disabled={busy || !!working || (typed[s.slug] ?? '').trim() !== s.name}>Remove files</button
          >
        </div>
      </form>
    {/each}
  {/if}
</section>
