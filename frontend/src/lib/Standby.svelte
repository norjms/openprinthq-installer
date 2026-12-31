<script>
  // A standby server's own page (V2-STBY-03 to V2-STBY-07): setting it up on a second machine, how current its
  // copy is, taking the hub over, and, on a server whose hub was taken over, what to do with it.
  import { onDestroy, onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { base } from '#lib/base.js';
  import { ApiError, call, callAndReapply } from './api.js';
  import ErrorBox from './ErrorBox.svelte';
  import Icon from './Icon.svelte';

  /** @type {any} */
  let view = $state(null);
  /** @type {any} */
  let error = $state(null);
  let busy = $state(false);

  let folder = $state('');
  let passphrase = $state('');
  let credentials = $state({ access_key: '', secret_key: '', password: '' });
  const kind = $derived(
    folder.trim().toLowerCase().startsWith('s3://')
      ? 's3'
      : folder.trim().toLowerCase().startsWith('sftp://')
        ? 'sftp'
        : 'folder',
  );
  let otherOff = $state(false);
  let replace = $state(false);
  let leaving = $state(false);
  // On a server whose hub was taken over: 'follow' or 'here'.
  let choice = $state('');

  const role = $derived(view?.role ?? null);
  const setup = $derived(role === null || (role === 'stopped' && choice === 'follow'));
  const copyMade = $derived(view?.copy?.made ?? null);

  const when = (/** @type {string} */ iso) =>
    new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  const size = (/** @type {number} */ n) =>
    n > 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(n / 1e6))} MB`;
  const TITLES = {
    standby: 'This is the standby server',
    stopped: 'The hub runs on another server',
  };

  /** @param {() => Promise<void>} fn */
  async function act(fn) {
    busy = true;
    try {
      await fn();
      error = null;
    } catch (e) {
      error = e instanceof ApiError ? e.error : { code: 'INTERNAL_ERROR', message: String(e) };
    } finally {
      busy = false;
    }
  }

  const read = async () => {
    view = await call('GET', '/standby');
    if (view.role === 'main') await goto(`${base}/`);
  };
  /** @type {ReturnType<typeof setInterval> | undefined} */
  let timer;
  onMount(() => {
    act(read);
    timer = setInterval(() => {
      if (!busy && role) read().catch(() => {});
    }, 5000);
  });
  onDestroy(() => clearInterval(timer));

  const follow = () =>
    act(async () => {
      view = await call('POST', '/standby/follow', { folder, passphrase, credentials, confirm: replace });
      passphrase = '';
      choice = '';
    });
  const takeOver = () =>
    act(async () => {
      await callAndReapply('/standby/take-over', { other_is_off: otherOff });
      await goto(`${base}/`);
    });
  const runHere = () =>
    act(async () => {
      await call('POST', '/standby/run-here', { other_is_off: otherOff });
      await goto(`${base}/`);
    });
  const leave = () =>
    act(async () => {
      await call('POST', '/standby/leave');
      await goto(`${base}/`);
    });
</script>

<div class="head">
  <p class="eyebrow">Standby server</p>
  <h2 class="title" data-testid="standby-heading">
    {role === 'standby' ? TITLES.standby : role === 'stopped' ? TITLES.stopped : 'Make this a standby server'}
  </h2>
  {#if role === 'standby'}
    <p class="lede">
      It keeps a copy of <b>{view.hub}</b> and can run it if the main server breaks. It never takes over by itself.
    </p>
  {:else if role === 'stopped'}
    <p class="lede">
      Another server took <b>{view.hub}</b> over{view.taken_at ? ` on ${when(view.taken_at)}` : ''}. The hub
      is stopped on this machine, because two running hubs could both send jobs to the same printers. Its data
      is still here.
    </p>
  {:else}
    <p class="lede">
      This machine then keeps a current copy of a hub that runs on another machine, and can take over if that
      one breaks. <a href={`${base}/`}>Install a hub here instead</a>
    </p>
  {/if}
</div>

<div class="body scroll">
  {#if error}<ErrorBox {error} />{/if}

  {#if role === 'standby'}
    <section class="panel stack" aria-labelledby="copy-title" data-testid="standby-copy">
      <div class="line">
        <h3 class="panel-title" id="copy-title">The copy</h3>
        {#if view.ready}
          <span class="chip ok" data-testid="standby-ready"
            ><Icon name="check" size={12} />Ready to take over</span
          >
        {:else}
          <span class="chip live" data-testid="standby-ready">Getting ready</span>
        {/if}
      </div>
      <dl>
        <div>
          <dt>Databases from</dt>
          <dd>{copyMade ? when(copyMade) : 'Not here yet'}</dd>
        </div>
        <div>
          <dt>Size</dt>
          <dd>{view.copy ? size(view.copy.size) : 'None yet'}</dd>
        </div>
        <div data-testid="standby-models">
          <dt>Model files</dt>
          <dd>
            {#if view.models?.state === 'none'}Not backed up on the main server
            {:else if view.models?.state === 'done'}{size(view.models.size)}, from {when(view.models.at)}
            {:else if view.models}Copying, {view.models.percent ?? 0}% of {size(view.models.size)}
            {:else}Not here yet{/if}
          </dd>
        </div>
        <div>
          <dt>Programs</dt>
          <dd>
            {#if view.images?.ready}All downloaded{:else if view.images}{view.images.done} of {view.images.of} downloaded{:else}Not
              yet{/if}
          </dd>
        </div>
        <div>
          <dt>Copied from</dt>
          <dd><code>{view.folder}</code></dd>
        </div>
      </dl>
      {#if view.error}<ErrorBox error={view.error} kind="warning" />{/if}
      <div class="actions">
        <button
          type="button"
          class="secondary sm"
          disabled={busy}
          onclick={() => act(async () => void (view = await call('POST', '/standby/check')))}
          >Check now</button
        >
      </div>
    </section>

    <section class="panel stack" aria-labelledby="take-title" data-testid="standby-take-over">
      <div class="line">
        <h3 class="panel-title" id="take-title">Take over</h3>
        {#if view.main?.answers}
          <span class="chip ok" data-testid="main-answers"
            ><Icon name="dot" size={10} />The main server answers</span
          >
        {:else if view.main}
          <span class="chip bad" data-testid="main-answers"
            ><Icon name="alert" size={12} />The main server doesn't answer{view.main_answered
              ? ` since ${when(view.main_answered)}`
              : ''}</span
          >
        {/if}
      </div>
      <p class="body-2">
        The hub then runs here with the copy above. What happened on the main server after
        {copyMade ? when(copyMade) : 'the last copy'} is not in it.
        {#if view.models?.state === 'none'}<b>Neither are the model files</b>, which the main server does not
          back up: the models are listed, but their files are missing.{/if}
        {#if view.address}Afterwards, point <b>{view.hub}</b> at <code>{view.address}</code> in your router or DNS.
          A Cloudflare tunnel moves by itself.{/if}
      </p>
      {#if view.main?.answers}
        <p class="body-2">Switch the main server off first. While it answers, taking over is refused.</p>
      {/if}
      <form
        class="stack"
        onsubmit={(e) => {
          e.preventDefault();
          takeOver();
        }}
      >
        <div class="option">
          <input type="checkbox" class="toggle" id="other-off" bind:checked={otherOff} />
          <label for="other-off">The main server is switched off</label>
        </div>
        <div class="actions">
          <button type="submit" class="danger" disabled={busy || !otherOff || !view.copy}>Take over</button>
        </div>
      </form>
    </section>

    <section class="panel stack" aria-labelledby="leave-title">
      <h3 class="panel-title" id="leave-title">Stop being a standby server</h3>
      <p class="body-2">This machine's copy is removed. The main server and its backups stay as they are.</p>
      <div class="actions">
        {#if leaving}
          <button type="button" class="danger sm" disabled={busy} onclick={leave}>Yes, remove the copy</button
          >
          <button type="button" class="ghost sm" onclick={() => (leaving = false)}>Cancel</button>
        {:else}
          <button type="button" class="secondary sm" onclick={() => (leaving = true)}>Remove the copy</button>
        {/if}
      </div>
    </section>
  {/if}

  {#if role === 'stopped'}
    <fieldset class="choices" data-testid="standby-choices">
      <legend class="sr-only">What to do with this server</legend>
      <div class="choice">
        <div class="choice-head">
          <input type="radio" id="choose-follow" name="after" value="follow" bind:group={choice} />
          <label for="choose-follow">Make this the standby server</label>
          <span class="dot" aria-hidden="true"></span>
        </div>
        <p class="body-2">
          This machine follows the other server from now on. Its own older copy of the hub is removed. Its
          model files stay.
        </p>
      </div>
      <div class="choice">
        <div class="choice-head">
          <input type="radio" id="choose-here" name="after" value="here" bind:group={choice} />
          <label for="choose-here">Run the hub here</label>
          <span class="dot" aria-hidden="true"></span>
        </div>
        <p class="body-2">
          The hub starts with the data still on this machine. What happened on the other server since is not
          in it.
        </p>
      </div>
    </fieldset>
    {#if choice === 'here'}
      <form
        class="panel stack"
        onsubmit={(e) => {
          e.preventDefault();
          runHere();
        }}
      >
        <div class="option">
          <input type="checkbox" class="toggle" id="other-off-here" bind:checked={otherOff} />
          <label for="other-off-here">The other server is switched off</label>
        </div>
        <div class="actions">
          <button type="submit" class="danger" disabled={busy || !otherOff}>Run the hub here</button>
        </div>
      </form>
    {/if}
  {/if}

  {#if view && setup}
    <form
      class="panel stack"
      data-testid="standby-setup"
      onsubmit={(e) => {
        e.preventDefault();
        follow();
      }}
    >
      <p class="body-2">
        First, on the main server, open Settings, Backups and turn on <b>Keep a standby server ready</b>.
      </p>
      <div class="field">
        <label for="standby-folder">Where the main server's backups go</label>
        <input id="standby-folder" bind:value={folder} required placeholder="/mnt/nas/openprinthq-backups" />
        <p class="help">
          The same place as on the main server: a network share mounted on this machine too, a bucket such as
          s3://my-bucket/openprinthq, or an SFTP server such as sftp://user@backup.example.com:22/openprinthq.
        </p>
      </div>
      {#if kind === 's3'}
        <div class="fields">
          <div class="field">
            <label for="standby-access">S3 access key</label>
            <input
              id="standby-access"
              type="password"
              autocomplete="off"
              bind:value={credentials.access_key}
            />
          </div>
          <div class="field">
            <label for="standby-secret">S3 secret key</label>
            <input
              id="standby-secret"
              type="password"
              autocomplete="off"
              bind:value={credentials.secret_key}
            />
          </div>
        </div>
      {:else if kind === 'sftp'}
        <div class="field">
          <label for="standby-password">SFTP password</label>
          <input id="standby-password" type="password" autocomplete="off" bind:value={credentials.password} />
        </div>
      {/if}
      <div class="field">
        <label for="standby-passphrase">Backup passphrase</label>
        <input id="standby-passphrase" type="password" autocomplete="off" bind:value={passphrase} required />
        <p class="help">The one chosen for the backups on the main server. It is not kept here.</p>
      </div>
      {#if role === 'stopped'}
        <div class="option">
          <input type="checkbox" class="toggle" id="standby-replace" bind:checked={replace} required />
          <label for="standby-replace"
            >Remove this machine's own copy of the hub, except its model files. This cannot be undone.</label
          >
        </div>
      {/if}
      <div class="actions">
        <button type="submit" disabled={busy || (role === 'stopped' && !replace)}>
          {busy ? 'Looking for the copy...' : 'Make this the standby server'}
        </button>
      </div>
    </form>
  {/if}
</div>

<style>
  .head {
    display: flex;
    flex-direction: column;
    gap: 6px;
    flex: none;
  }
  .body {
    flex: 1 1 auto;
    display: flex;
    flex-direction: column;
    gap: 16px;
    margin: -4px;
    padding: 4px;
  }
  .stack {
    display: flex;
    flex-direction: column;
    gap: 14px;
    flex: none;
  }
  .line {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px 16px;
  }
  dl {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
    gap: 12px 20px;
    margin: 0;
  }
  dt {
    font-size: 12px;
    color: var(--text-2);
  }
  dd {
    margin: 2px 0 0;
    overflow-wrap: anywhere;
  }
  .fields {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
    gap: 12px 16px;
  }
  .field {
    max-width: 40rem;
  }
</style>
