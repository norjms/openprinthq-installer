<script>
  // The hub's name after the install (OPHQ-69). The page itself is served at that name, so what happens next is
  // said here before anything changes. While the first installation has not finished (`first`), where the hub is
  // used is corrected here too (V2-NAME-02), and `act` shows the installation carrying on.
  import ErrorBox from './ErrorBox.svelte';

  /**
   * @type {{
   *   name: string,
   *   away: boolean,
   *   busy: boolean,
   *   call: (method: string, path: string, body?: unknown) => Promise<any>,
   *   first?: boolean,
   *   act?: (fn: () => Promise<any>) => Promise<void>,
   * }}
   */
  let { name, away, busy, call, first = false, act } = $props();
  // Where the hub is used, as answered until changed here.
  let place = $state(/** @type {string | null} */ (null));
  const wantsAway = $derived(place === null ? away : place === 'away');
  let wanted = $state('');
  let working = $state(false);
  let started = $state('');
  let error = $state(/** @type {any} */ (null));
  const next = $derived(
    (wanted.trim() || (first ? name : ''))
      .toLowerCase()
      .replace(/^https?:\/\//, '')
      .replace(/[/.]+$/, ''),
  );

  async function change(anyway = false) {
    working = true;
    error = null;
    try {
      if (first) {
        const st = await call('PUT', '/hostname', { hostname: next, anyway, away_from_home: wantsAway });
        await act?.(async () => st);
      } else {
        await call('PUT', '/hostname', { hostname: next, anyway });
        started = next;
      }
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
    {#if first}
      <p>
        You chose <b>{name}</b>, {away ? 'reached over the internet' : 'used only at home'}. If either is
        wrong, correct it here. The installation then carries on.
      </p>
    {:else}
      <p>People open this hub at <b>{name}</b>.</p>
    {/if}
    <form
      class="stack-sm"
      onsubmit={(e) => {
        e.preventDefault();
        change();
      }}
    >
      {#if first}
        <fieldset class="stack-sm">
          <legend class="label">Where will people use the hub?</legend>
          <div class="choices">
            <div class="choice">
              <input
                type="radio"
                id="place-home"
                name="place"
                checked={!wantsAway}
                onchange={() => (place = 'home')}
                disabled={busy || working}
              />
              <div class="choice-head">
                <label for="place-home">Only at home or in the workshop</label>
                <span class="dot" aria-hidden="true"></span>
              </div>
            </div>
            <div class="choice">
              <input
                type="radio"
                id="place-away"
                name="place"
                checked={wantsAway}
                onchange={() => (place = 'away')}
                disabled={busy || working}
              />
              <div class="choice-head">
                <label for="place-away">Away from home too, over the internet</label>
                <span class="dot" aria-hidden="true"></span>
              </div>
            </div>
          </div>
        </fieldset>
      {/if}
      <div class="field">
        <label for="hub-name-new">{first ? 'The right name, if it changes' : 'New name'}</label>
        <input
          id="hub-name-new"
          bind:value={wanted}
          placeholder={first ? name : away ? 'hub.example.org' : 'hub.lan'}
          autocapitalize="none"
          autocomplete="off"
          spellcheck="false"
          disabled={busy || working}
        />
      </div>
      <p class="body-2">
        {#if wantsAway}
          First point the name at your home's public address in the domain's DNS: Let's Encrypt checks it
          before it gives a certificate. With your DNS at Cloudflare and its token given, the installer does
          this.
        {:else if first}
          Your devices need to find this name at this machine. The installer shows how once it has finished.
        {:else}
          First add the name to your home's DNS, pointing at the hub, as for the name it has now.
        {/if}
        {#if !first}
          Changing it applies the installation again, which takes a few minutes. Nothing is removed.
          Afterward:
        {/if}
      </p>
      {#if !first}
        <ul class="body-2">
          <li>Everyone signs in again, at the new name.</li>
          <li>The phone apps, the browser and OrcaSlicer add-ons, and displays need the new address.</li>
          <li>The old name stops working.</li>
        </ul>
      {/if}
      {#if error}<ErrorBox {error} />{/if}
      <div class="actions">
        <button
          type="submit"
          class="secondary sm"
          disabled={busy || working || !next || (next === name && wantsAway === away)}
          >{working ? 'Checking the name' : first ? 'Correct it and carry on' : 'Change the name'}</button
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

<style>
  .stack-sm {
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
</style>
