<script>
  // The machine itself on the settings page (V2-MACH-01 to V2-MACH-03): its system's updates and a restart.
  // Read when the section opens; changed only after the owner said yes to what it says will happen.
  import { onDestroy, onMount } from 'svelte';
  import ErrorBox from './ErrorBox.svelte';
  import { ApiError } from './api.js';

  /**
   * @type {{
   *   busy: boolean,
   *   call: (method: string, path: string, body?: unknown) => Promise<any>,
   * }}
   */
  let { busy, call } = $props();

  /** @type {any} */
  let view = $state(null);
  /** @type {any} */
  let error = $state(null);
  let working = $state('');
  /** What is being confirmed: 'update', 'restart' or nothing. */
  let confirming = $state('');
  /** @type {ReturnType<typeof setTimeout> | undefined} */
  let timer;
  let gone = false;

  const updates = $derived(view?.updates ?? []);
  const security = $derived(updates.filter((/** @type {any} */ u) => u.security).length);
  const moving = $derived(view?.update === 'running' || !!view?.restarting);
  const when = (/** @type {string} */ t) => new Date(t).toLocaleString();
  const packages = (/** @type {number} */ n) => (n === 1 ? '1 update' : `${n} updates`);

  /** @param {any} e */
  const asError = (e) => (e instanceof ApiError ? e.error : { code: 'INTERNAL_ERROR', message: String(e) });

  function again() {
    clearTimeout(timer);
    if (!gone && moving) timer = setTimeout(watch, 5000);
  }

  // While the machine updates or restarts this page's own server may be away: that is expected, not an error.
  async function watch() {
    try {
      view = await call('GET', '/machine');
      error = null;
    } catch {
      /* asked again below */
    }
    again();
  }

  /**
   * @param {string} what
   * @param {string} method
   * @param {string} path
   */
  async function run(what, method, path) {
    working = what;
    error = null;
    try {
      view = await call(method, path);
    } catch (e) {
      error = asError(e);
    } finally {
      working = '';
      confirming = '';
      again();
    }
  }

  onMount(() => run('read', 'GET', '/machine'));
  onDestroy(() => {
    gone = true;
    clearTimeout(timer);
  });
</script>

<section class="panel stack-sm" aria-labelledby="machine-title" data-testid="machine">
  <h3 class="panel-title" id="machine-title">System updates and restart</h3>
  {#if !view && !error}
    <p class="body-2" role="status">Asking the machine how it stands...</p>
  {/if}
  {#if view}
    <p class="body-2" data-testid="machine-system">
      {view.os}, Linux {view.kernel}.{view.started_at ? ` Running since ${when(view.started_at)}.` : ''}
    </p>
    {#if view.restarting}
      <p class="chip warn" role="status" data-testid="machine-state">
        The machine is restarting. This page comes back by itself in a few minutes.
      </p>
    {:else if view.update === 'running'}
      <p class="chip warn" role="status" data-testid="machine-state">
        Updates are being installed. This can take several minutes, and this page may be away for a moment.
      </p>
    {:else}
      {#if view.restart_needed}
        <p class="chip warn" data-testid="machine-state">Installed updates need a restart to take effect.</p>
      {/if}
      {#if view.update === 'failed'}
        <p class="chip warn">
          The last updates did not all install. Try again; if it happens again, look at the machine's own log
          for openprinthq-system-update.
        </p>
      {/if}
      {#if view.can_update}
        <p class="body-2" data-testid="machine-updates">
          {#if updates.length}
            {packages(updates.length)} waiting{security ? `, ${security} of them for security` : ''}.
          {:else}
            No updates are waiting.
          {/if}
          {view.checked_at ? `Last checked here ${when(view.checked_at)}.` : ''}
        </p>
        {#if updates.length}
          <details>
            <summary>What would be installed</summary>
            <ul class="plain">
              {#each updates as u (u.name)}
                <li>
                  {u.name}
                  {u.from ? `${u.from} to ${u.to}` : `${u.to} (new)`}{u.security ? ', security' : ''}
                </li>
              {/each}
            </ul>
          </details>
        {/if}
      {:else if view.appliance}
        <p class="body-2">This machine's updates are installed from its own page.</p>
      {:else}
        <p class="body-2">This machine's updates cannot be installed from here.</p>
      {/if}
    {/if}
  {/if}
  {#if error}<ErrorBox {error} />{/if}
  {#if confirming}
    <div class="panel hint stack-sm" role="group" aria-label="Please confirm" data-testid="machine-confirm">
      <p class="body-2">
        {#if confirming === 'update'}
          <b>Install {packages(updates.length)} now?</b> No package is removed, and settings files you changed stay.
          If Docker is among them, OpenPrintHQ stops for a minute or two.
        {:else}
          <b>Restart the machine now?</b> OpenPrintHQ and everything else on this machine stop, and start again
          by themselves. That usually takes a few minutes.
        {/if}
      </p>
      <div class="actions">
        <button
          type="button"
          disabled={busy || !!working}
          onclick={() => run(confirming, 'POST', `/machine/${confirming}`)}
          >{confirming === 'update' ? 'Yes, install them' : 'Yes, restart it'}</button
        >
        <button type="button" class="secondary" disabled={!!working} onclick={() => (confirming = '')}
          >Cancel</button
        >
      </div>
    </div>
  {:else if !moving}
    <div class="actions">
      {#if view?.can_update && updates.length}
        <button type="button" disabled={busy || !!working} onclick={() => (confirming = 'update')}
          >Install updates</button
        >
      {/if}
      {#if view?.can_restart}
        <button
          type="button"
          class={view.restart_needed ? '' : 'secondary'}
          disabled={busy || !!working}
          onclick={() => (confirming = 'restart')}>Restart the machine</button
        >
      {/if}
      <button
        type="button"
        class="secondary sm"
        disabled={busy || !!working}
        onclick={() => run('check', 'POST', '/machine/check')}
        >{working === 'check' ? 'Checking...' : 'Check now'}</button
      >
    </div>
  {/if}
</section>
