<script>
  // Printers on the summary (B41, V2-PRINT-01, V2-PRINT-02): the installation is run from here after the
  // install, so printers are added here, not verified. It lists what OpenPrintHQ Link sees and what is in
  // OpenPrintHQ Farm, and adds a printer with only what its owner knows. That goes to the farm and is not kept.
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

  /** @type {any} */
  let view = $state(null);
  /** @type {any} */
  let error = $state(null);
  let working = $state(false);
  let added = $state('');
  let removed = $state('');
  /** The farm printer whose removal is being confirmed: { id, name }, or null. */
  /** @type {{ id: any, name: string } | null} */
  let confirming = $state(null);
  /** The printer site whose removal is being confirmed (V2-LINK-08), or null. */
  /** @type {any} */
  let leaving = $state(null);
  let siteRemoved = $state('');
  /** The printer being added: one Link sees (by its address), or 'other' for one added by address. */
  let open = $state('');
  let form = $state({ family: 'bambu', name: '', address: '', serial: '', model: '', secret: '' });

  const kinds = $derived(
    Object.fromEntries((view?.kinds ?? []).map((/** @type {any} */ k) => [k.family, k])),
  );
  const kind = $derived(kinds[form.family]);
  /** The 198.18 addresses the Link server gives printers: used behind the scenes, never shown (B43). */
  const linked = (/** @type {string} */ a) => /^198\.1[89]\./.test(String(a ?? ''));
  const toAdd = $derived((view?.seen ?? []).filter((/** @type {any} */ p) => !p.in_farm));

  /** @param {any} e */
  const asError = (e) => (e instanceof ApiError ? e.error : { code: 'INTERNAL_ERROR', message: String(e) });

  async function load() {
    try {
      view = await call('GET', '/printers');
      error = null;
    } catch (e) {
      error = asError(e);
    }
  }

  /** @param {any} p */
  function start(p) {
    added = '';
    error = null;
    if (p) {
      open = p.address;
      form = {
        family: p.family,
        name: p.name,
        address: p.address,
        serial: p.serial,
        model: p.model,
        secret: '',
      };
    } else {
      open = 'other';
      form = { family: 'bambu', name: '', address: '', serial: '', model: '', secret: '' };
    }
  }

  async function add(/** @type {SubmitEvent} */ e) {
    e.preventDefault();
    working = true;
    try {
      const got = await call('POST', '/printers', { ...form });
      view = got.printers;
      added = got.added?.name ?? form.name;
      open = '';
      error = null;
    } catch (err) {
      error = asError(err);
    } finally {
      form.secret = '';
      working = false;
    }
  }

  /** @param {any} id @param {string} name */
  function askRemove(id, name) {
    added = '';
    removed = '';
    error = null;
    open = '';
    confirming = { id, name: name || 'this printer' };
  }

  async function remove() {
    if (!confirming) return;
    working = true;
    try {
      const got = await call('DELETE', `/printers/${encodeURIComponent(String(confirming.id))}`);
      view = got.printers;
      removed = confirming.name;
      confirming = null;
      error = null;
    } catch (err) {
      error = asError(err);
    } finally {
      working = false;
    }
  }

  /** @param {any} site */
  function askRemoveSite(site) {
    siteRemoved = '';
    error = null;
    leaving = site;
  }

  async function removeSite() {
    if (!leaving) return;
    working = true;
    try {
      const got = await call('DELETE', `/link/sites/${encodeURIComponent(String(leaving.id))}`);
      siteRemoved = leaving.name;
      leaving = null;
      error = null;
      if (got.printers) view = got.printers;
      else await load();
    } catch (err) {
      error = asError(err);
    } finally {
      working = false;
    }
  }

  /** @param {any} at */
  const day = (at) => {
    const d = new Date(at);
    return at && !isNaN(d.getTime())
      ? d.toLocaleDateString('en-US', { year: 'numeric', month: 'long', day: 'numeric' })
      : '';
  };
  /** @param {string[]} names */
  const list = (names) =>
    names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`;
  /** @param {any} f */
  const whereIs = (f) =>
    !linked(f.address)
      ? "On this machine's network"
      : view?.sites_known
        ? 'At no printer site now'
        : 'Through OpenPrintHQ Link';

  onMount(load);
</script>

{#if view?.sites?.length || siteRemoved}
  <section class="panel stack-sm" aria-labelledby="sites-title" data-testid="sites">
    <div class="section-head">
      <h3 class="panel-title" id="sites-title">Printer sites</h3>
      <p class="body-2">
        The places that reach this hub through OpenPrintHQ Link. Remove one when its computer is lost, stolen
        or no longer used.
      </p>
    </div>
    {#if siteRemoved}<p class="chip ok" data-testid="site-removed">
        {siteRemoved} no longer reaches this hub.
      </p>{/if}
    {#if view?.sites?.length}
      <table class="printers">
        <thead>
          <tr><th>Site</th><th>Now</th><th>In the farm</th><th></th></tr>
        </thead>
        <tbody>
          {#each view.sites as s (s.id)}
            <tr data-site={s.id}>
              <th scope="row"
                >{s.name}{#if day(s.paired_at)}<span class="help detail">Paired {day(s.paired_at)}</span
                  >{/if}</th
              >
              <td>{s.connected ? 'Connected' : 'Not connected'}</td>
              <td>{list(s.in_farm ?? []) || 'No printers'}</td>
              <td class="end">
                <button
                  type="button"
                  class="ghost sm"
                  aria-label={`Remove the site ${s.name}`}
                  disabled={busy || working}
                  onclick={() => askRemoveSite(s)}>Remove</button
                >
              </td>
            </tr>
            {#if leaving?.id === s.id}
              <tr><td colspan="4">{@render siteConfirm()}</td></tr>
            {/if}
          {/each}
        </tbody>
      </table>
    {/if}
  </section>
{/if}

<section class="panel stack-sm" aria-labelledby="printers-title" data-testid="printers">
  <div class="section-head">
    <h3 class="panel-title" id="printers-title">Printers</h3>
    <p class="body-2">
      Add printers to OpenPrintHQ Farm here, now or any time later, or remove one you no longer want there.
      Each needs only what you see on the printer or in its own settings, which goes to the farm and is not
      kept by the installer.
    </p>
  </div>
  {#if error}<ErrorBox {error} />{/if}
  {#if added}<p class="chip ok" data-testid="printer-added">{added} is in OpenPrintHQ Farm.</p>{/if}
  {#if removed}<p class="chip ok" data-testid="printer-removed">
      {removed} is no longer in OpenPrintHQ Farm.
    </p>{/if}
  {#if view}
    <table class="printers" data-testid="printers-seen">
      <thead>
        <tr><th>Printer</th><th>Kind</th><th>Where</th><th></th></tr>
      </thead>
      <tbody>
        {#each view.seen as p (p.address)}
          <tr data-printer={p.address}>
            <th scope="row">{p.name || p.kind}{p.model && p.model !== p.name ? ` (${p.model})` : ''}</th>
            <td>{p.kind}</td>
            <td>
              {p.where}{p.online ? '' : ', not answering'}
              {#if p.found_at}<span class="help detail">{p.found_at} on that network</span>{/if}
              {#if p.orcaslicer_name}<span class="help detail" data-testid="orcaslicer-name"
                  >In OrcaSlicer: <code>{p.orcaslicer_name}</code></span
                >{/if}
            </td>
            <td class="end">
              {#if p.in_farm}
                <span class="chip ok">In the farm as {p.in_farm}</span>
                {#if p.in_farm_id != null}
                  <button
                    type="button"
                    class="ghost sm"
                    disabled={busy || working}
                    onclick={() => askRemove(p.in_farm_id, p.in_farm)}>Remove</button
                  >
                {/if}
              {:else if p.can_add}
                <button type="button" class="secondary sm" disabled={busy || working} onclick={() => start(p)}
                  >Add</button
                >
              {/if}
            </td>
          </tr>
          {#if open === p.address}
            <tr><td colspan="4">{@render addForm()}</td></tr>
          {/if}
          {#if p.in_farm_id != null && confirming && String(confirming.id) === String(p.in_farm_id)}
            <tr><td colspan="4">{@render removeConfirm()}</td></tr>
          {/if}
        {/each}
        {#each view.farm.filter((/** @type {any} */ f) => !view.seen.some((/** @type {any} */ p) => p.address === f.address)) as f (f.id)}
          <tr data-printer={f.address}>
            <th scope="row">{f.name}</th>
            <td>{f.connection_type}</td>
            <td>
              {whereIs(f)}
              {#if !linked(f.address)}<span class="help detail">{f.address}</span>{/if}
            </td>
            <td class="end">
              <span class="chip ok">In the farm</span>
              <button
                type="button"
                class="ghost sm"
                disabled={busy || working}
                onclick={() => askRemove(f.id, f.name)}>Remove</button
              >
            </td>
          </tr>
          {#if confirming && String(confirming.id) === String(f.id)}
            <tr><td colspan="4">{@render removeConfirm()}</td></tr>
          {/if}
        {/each}
        {#if !view.seen.length && !view.farm.length}
          <tr
            ><td colspan="4"
              >No printers yet. Connect a printer site above, or add a printer by its address.</td
            ></tr
          >
        {/if}
      </tbody>
    </table>
    <p class="body-2" data-testid="printers-count">
      {toAdd.length
        ? `${toAdd.length} printer${toAdd.length === 1 ? '' : 's'} not in the farm yet.`
        : 'Every printer found is in the farm.'}
    </p>
    <div class="actions">
      <button type="button" class="ghost sm" disabled={busy || working} onclick={() => start(null)}
        >Add a printer by its address</button
      >
      <button type="button" class="ghost sm" disabled={busy || working} onclick={load}>Look again</button>
    </div>
    {#if open === 'other'}{@render addForm()}{/if}
  {:else if !error}
    <p class="body-2">Looking for printers...</p>
  {/if}
</section>

{#snippet siteConfirm()}
  <div class="stack-sm remove" role="group" aria-label="Remove a printer site" data-testid="site-remove">
    <p class="body-2"><b>Remove the site {leaving?.name}?</b></p>
    <p class="help">
      Its computer is cut off from this hub at once and can't come back with the key it has, whoever has that
      computer.
    </p>
    {#if leaving?.in_farm?.length}
      <p class="help">
        {list(leaving.in_farm)}
        {leaving.in_farm.length === 1 ? 'stays' : 'stay'} in the farm with the print history, but offline. A print
        that is running there goes on, and the farm no longer follows it. Remove {leaving.in_farm.length === 1
          ? 'it'
          : 'them'} below if you won't connect that place again.
      </p>
    {/if}
    <p class="help">
      To connect that place again, make a new pairing code, then remove its printers below and add them again.
    </p>
    <div class="actions">
      <button type="button" class="danger sm" disabled={working} onclick={removeSite}
        >{working ? 'Removing...' : `Remove ${leaving?.name}`}</button
      >
      <button type="button" class="ghost sm" disabled={working} onclick={() => (leaving = null)}
        >Cancel</button
      >
    </div>
  </div>
{/snippet}

{#snippet removeConfirm()}
  <div class="stack-sm remove" role="group" aria-label="Remove a printer" data-testid="printer-remove">
    <p class="body-2"><b>Remove {confirming?.name} from OpenPrintHQ Farm?</b></p>
    <p class="help">
      Its print history stays in the farm and its queued jobs go back to the unassigned pool. Nothing on the
      printer itself changes, and you can add it again here later.
    </p>
    <div class="actions">
      <button type="button" class="danger sm" disabled={working} onclick={remove}
        >{working ? 'Removing...' : `Remove ${confirming?.name}`}</button
      >
      <button type="button" class="ghost sm" disabled={working} onclick={() => (confirming = null)}
        >Cancel</button
      >
    </div>
  </div>
{/snippet}

{#snippet addForm()}
  <form class="stack-sm add" onsubmit={add} data-testid="printer-form">
    {#if open === 'other'}
      <div class="field">
        <label for="printer-kind">Kind of printer</label>
        <select id="printer-kind" bind:value={form.family}>
          {#each view.kinds as k (k.family)}<option value={k.family}
              >{k.title}{k.not_tested && k.family !== 'moonraker' ? ', not tested yet' : ''}</option
            >{/each}
        </select>
      </div>
      <div class="field">
        <label for="printer-address">Its address</label>
        <input id="printer-address" bind:value={form.address} placeholder="192.0.2.40" required />
      </div>
    {/if}
    {#if kind?.not_tested && !/\bU1\b/i.test(form.model)}
      <p class="help" data-testid="not-tested">
        {kind.not_tested} Stay beside the printer for the first print.
      </p>
    {/if}
    <div class="field">
      <label for="printer-name">Its name in the farm</label>
      <input id="printer-name" bind:value={form.name} placeholder={kind?.title ?? ''} />
    </div>
    {#if kind?.needs_serial && (open === 'other' || !form.serial)}
      <div class="field">
        <label for="printer-serial">Serial number</label>
        <input id="printer-serial" bind:value={form.serial} required />
      </div>
    {/if}
    {#if kind?.secret_label}
      <div class="field">
        <label for="printer-secret">{kind.secret_label}{kind.secret_required ? '' : ' (optional)'}</label>
        <input
          id="printer-secret"
          type="password"
          autocomplete="off"
          bind:value={form.secret}
          required={kind.secret_required}
        />
        <p class="help">{kind.secret_help}</p>
      </div>
    {/if}
    <div class="actions">
      <button type="submit" class="primary sm" disabled={working}>Add to OpenPrintHQ Farm</button>
      <button type="button" class="ghost sm" disabled={working} onclick={() => (open = '')}>Cancel</button>
    </div>
  </form>
{/snippet}

<style>
  .printers {
    width: 100%;
    border-collapse: collapse;
    font-size: 14px;
  }
  .printers th,
  .printers td {
    text-align: left;
    vertical-align: middle;
    padding: 8px 10px 8px 0;
    border-top: 1px solid var(--row-line);
  }
  .printers thead th {
    border-top: none;
    font-weight: 600;
  }
  .printers tbody th {
    font-weight: 500;
  }
  .end {
    text-align: right;
    white-space: nowrap;
  }
  .detail {
    display: block;
    font-size: 12px;
  }
  .remove {
    max-width: 520px;
    padding: 4px 0 8px;
    white-space: normal;
  }
  .end .ghost {
    margin-left: 8px;
  }
  .add {
    max-width: 520px;
    padding: 4px 0 8px;
  }
</style>
