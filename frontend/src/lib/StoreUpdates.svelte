<script>
  // The store's updates on the summary (V2-UPD-01, V2-UPD-02): what the last check did, the major releases
  // waiting for the owner, and a rollback to the snapshot taken before the last update.
  import ErrorBox from './ErrorBox.svelte';

  /**
   * @type {{
   *   updates: any,
   *   busy: boolean,
   *   act: (fn: () => Promise<any>) => Promise<void>,
   *   call: (method: string, path: string, body?: unknown) => Promise<any>,
   * }}
   */
  let { updates, busy, act, call } = $props();

  const withState = async (/** @type {Promise<any>} */ pending) => {
    await pending;
    return call('GET', '/state');
  };
  const last = $derived(updates?.last ?? null);
  const held = $derived(last?.held ?? []);
  /** @type {Record<string, string>} */
  const STATES = {
    up_to_date: 'Up to date.',
    held: 'Only major releases are waiting, for you to apply.',
    updated: 'Updated.',
    rolled_back: 'The update failed, so the store was put back as it was.',
    rolled_back_by_owner: 'Rolled back to the snapshot.',
    failed: 'The check did not finish.',
  };
  /** @type {Record<string, string>} */
  const NAMES = { wordpress: 'WordPress', woocommerce: 'WooCommerce' };
  const name = (/** @type {string} */ what) => NAMES[what] ?? what;
</script>

<section class="panel stack-sm" aria-labelledby="store-updates-title" data-testid="store-updates">
  <h3 class="panel-title" id="store-updates-title">Store updates</h3>
  <p class="body-2">
    Minor and security releases of WordPress and WooCommerce apply on their own each night, after a snapshot of
    the store. A major release waits here for you.
  </p>
  {#if last}
    <p data-testid="store-updates-last">
      {STATES[last.state] ?? last.state}
      {#if last.applied?.length}
        {last.applied.map((/** @type {any} */ u) => `${name(u.what)} ${u.current} to ${u.to}`).join(', ')}.
      {/if}
    </p>
    {#if last.error}<ErrorBox error={last.error} />{/if}
  {:else}
    <p data-testid="store-updates-last">Not checked yet.</p>
  {/if}
  {#if held.length}
    <ul class="plain" data-testid="store-updates-held">
      {#each held as u (u.what)}
        <li>{name(u.what)} {u.current} to {u.to} (major)</li>
      {/each}
    </ul>
  {/if}
  <div class="actions">
    <button
      type="button"
      class="secondary sm"
      disabled={busy || updates?.running}
      onclick={() => act(() => withState(call('POST', '/store/updates', { include_major: false })))}
      >Check now</button
    >
    {#if held.length}
      <button
        type="button"
        class="secondary sm"
        disabled={busy || updates?.running}
        onclick={() => act(() => withState(call('POST', '/store/updates', { include_major: true })))}
        >Apply the major releases</button
      >
    {/if}
    {#if updates?.snapshot}
      <button
        type="button"
        class="ghost sm"
        disabled={busy || updates?.running}
        onclick={() => act(() => withState(call('POST', '/store/updates/rollback')))}
        >Roll back to the snapshot before the last update</button
      >
    {/if}
  </div>
</section>
