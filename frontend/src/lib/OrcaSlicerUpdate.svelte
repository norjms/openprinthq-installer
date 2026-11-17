<script>
  // A newer OrcaSlicer for the desktop and the farm's slicing service, on the summary (V2-ORCA-17): offered,
  // never installed until the owner chooses Install.
  import ErrorBox from './ErrorBox.svelte';

  /**
   * @type {{
   *   update: any,
   *   busy: boolean,
   *   act: (fn: () => Promise<any>) => Promise<void>,
   *   call: (method: string, path: string, body?: unknown) => Promise<any>,
   * }}
   */
  let { update, busy, act, call } = $props();

  const withState = async (/** @type {Promise<any>} */ pending) => {
    await pending;
    return call('GET', '/state');
  };
  const offer = $derived(update?.offer ?? null);
  const checked = $derived(update?.checked_at ? new Date(update.checked_at).toLocaleString() : null);
</script>

<section class="panel stack-sm" aria-labelledby="orca-update-title" data-testid="orcaslicer-update">
  <h3 class="panel-title" id="orca-update-title">
    {offer ? `OrcaSlicer ${offer.version} is ready` : 'OrcaSlicer'}
  </h3>
  <p class="body-2" data-testid="orcaslicer-update-running">
    The OrcaSlicer desktop and the farm's slicing service run OrcaSlicer {update.version} ({update.running}).
    {#if !offer}
      {checked ? `Last checked for a newer release ${checked}.` : 'Not checked for a newer release yet.'}
    {/if}
  </p>
  {#if offer}
    <p class="body-2" data-testid="orcaslicer-update-offer">
      Installing {offer.desktop_tag} replaces both. People's profiles, projects and files stay. Anyone using the
      desktop is disconnected for a minute while it restarts.
    </p>
  {/if}
  {#if update.error}<ErrorBox error={update.error} />{/if}
  <div class="actions">
    {#if offer}
      <button type="button" disabled={busy} onclick={() => act(() => call('POST', '/orcaslicer/update'))}
        >Install OrcaSlicer {offer.version}</button
      >
    {/if}
    <button
      type="button"
      class="secondary sm"
      disabled={busy}
      onclick={() => act(() => withState(call('POST', '/orcaslicer/update/check')))}>Check now</button
    >
  </div>
</section>
