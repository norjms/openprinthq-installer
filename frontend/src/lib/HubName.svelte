<script>
  // The hub's name after the install (OPHQ-69). The page itself is served at that name, so what happens next is
  // said here before anything changes.
  import ErrorBox from './ErrorBox.svelte';

  /**
   * @type {{
   *   name: string,
   *   away: boolean,
   *   busy: boolean,
   *   call: (method: string, path: string, body?: unknown) => Promise<any>,
   * }}
   */
  let { name, away, busy, call } = $props();
  let wanted = $state('');
  let working = $state(false);
  let started = $state('');
  let error = $state(/** @type {any} */ (null));
  const next = $derived(
    wanted
      .trim()
      .toLowerCase()
      .replace(/^https?:\/\//, '')
      .replace(/[/.]+$/, ''),
  );

  async function change(anyway = false) {
    working = true;
    error = null;
    try {
      await call('PUT', '/hostname', { hostname: next, anyway });
      started = next;
    } catch (e) {
      error = /** @type {any} */ (e).error;
    } finally {
      working = false;
    }
  }
</script>

<section class="panel stack-sm" aria-labelledby="hub-name-title" data-testid="hub-name">
  <h3 class="panel-title" id="hub-name-title">The hub's name</h3>
  {#if started}
    <p role="status">
      The hub is moving to <b>{started}</b>. This takes a few minutes, and this page stops answering at the
      old name. Open <a href={`https://${started}`}>https://{started}</a> then, and sign in again.
    </p>
  {:else}
    <p>People open this hub at <b>{name}</b>.</p>
    <form
      class="stack-sm"
      onsubmit={(e) => {
        e.preventDefault();
        change();
      }}
    >
      <label
        >New name
        <input
          bind:value={wanted}
          placeholder={away ? 'hub.example.org' : 'hub.lan'}
          autocapitalize="none"
          autocomplete="off"
          spellcheck="false"
          disabled={busy || working}
        /></label
      >
      <p class="body-2">
        {#if away}
          First point the name at your home's public address in the domain's DNS: Let's Encrypt checks it
          before it gives a certificate.
        {:else}
          First add the name to your home's DNS, pointing at the hub, as for the name it has now.
        {/if}
        Changing it applies the installation again, which takes a few minutes. Nothing is removed. Afterward:
      </p>
      <ul class="body-2">
        <li>Everyone signs in again, at the new name.</li>
        <li>The phone apps, the browser and OrcaSlicer add-ons, and displays need the new address.</li>
        <li>The old name stops working.</li>
      </ul>
      {#if error}<ErrorBox {error} />{/if}
      <div class="actions">
        <button type="submit" class="secondary sm" disabled={busy || working || !next || next === name}
          >{working ? 'Checking the name' : 'Change the name'}</button
        >
        {#if error?.code === 'HOSTNAME_NOT_FOUND'}
          <button type="button" class="ghost sm" disabled={busy || working} onclick={() => change(true)}
            >Change it anyway</button
          >
        {/if}
      </div>
    </form>
  {/if}
</section>
