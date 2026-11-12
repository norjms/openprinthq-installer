<script>
  // OrcaSlicer in the browser on the summary (V2-ORCA-09): one desktop for everyone, or one for each person,
  // changed by applying the installation again. People's desktop files are kept either way.
  import ErrorBox from './ErrorBox.svelte';

  /**
   * @type {{
   *   desktops: any,
   *   busy: boolean,
   *   act: (fn: () => Promise<any>) => Promise<void>,
   *   call: (method: string, path: string, body?: unknown) => Promise<any>,
   * }}
   */
  let { desktops, busy, act, call } = $props();

  const perPerson = $derived(desktops.current === 'per-person');
  const change = (/** @type {string} */ to) =>
    act(async () => {
      await call('POST', '/orcaslicer/desktops', { desktops: to });
      return call('GET', '/state');
    });
</script>

<section class="panel stack-sm" aria-labelledby="orca-desktops-title" data-testid="orca-desktops">
  <h3 class="panel-title" id="orca-desktops-title">OrcaSlicer in the browser</h3>
  <p data-testid="orca-desktops-now">
    {#if perPerson}
      Each person has a desktop of their own. It starts when they open OrcaSlicer and stops 30 minutes after
      they close it.
    {:else}
      Everyone shares one desktop, with the same printers, settings and screen.
    {/if}
  </p>
  {#if !perPerson && !desktops.per_person_allowed}
    <ErrorBox error={desktops.refused} />
  {/if}
  <div class="actions">
    {#if perPerson}
      <button type="button" class="secondary sm" disabled={busy} onclick={() => change('shared')}
        >Share one desktop</button
      >
    {:else if desktops.per_person_allowed}
      <button type="button" class="secondary sm" disabled={busy} onclick={() => change('per-person')}
        >Give each person a desktop</button
      >
    {/if}
  </div>
  <p class="body-2">
    Changing this applies the installation again. Nobody's files are removed: the shared desktop's settings
    become the owner's own the first time, and each person keeps theirs if you switch back.
  </p>
</section>
