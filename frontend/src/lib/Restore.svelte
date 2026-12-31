<script>
  import { base } from '#lib/base.js';
  // Restoring a backup: choose it, check it, change the names if the hub moves, and confirm anything it
  // would replace (V1-BACK-04, V1-BACK-06). The progress then shows on the installation page.
  import { goto } from '$app/navigation';
  import { ApiError, call, callAndReapply } from './api.js';
  import ErrorBox from './ErrorBox.svelte';
  import Icon from './Icon.svelte';

  let folder = $state('');
  // A bucket or an SFTP server needs its credentials here, on a machine that has none yet (round 29).
  let credentials = $state({ access_key: '', secret_key: '', password: '' });
  const kind = $derived(
    folder.trim().toLowerCase().startsWith('s3://')
      ? 's3'
      : folder.trim().toLowerCase().startsWith('sftp://')
        ? 'sftp'
        : 'folder',
  );
  let name = $state('');
  let passphrase = $state('');
  /** @type {any[] | null} */
  let listing = $state(null);
  /** @type {any} */
  let checked = $state(null);
  /** @type {Record<string, string>} */
  let hostnames = $state({});

  // The backup's date in the browser's own words and time zone, not the raw ISO timestamp.
  const made = (/** @type {string} */ iso) => {
    const when = new Date(iso);
    return Number.isNaN(when.getTime())
      ? iso
      : when.toLocaleString(undefined, { dateStyle: 'long', timeStyle: 'short' });
  };
  // The hub's own name first: it is the one people type.
  const order = ['hub', 'store'];
  const hubFirst = (/** @type {string} */ a, /** @type {string} */ b) =>
    (order.indexOf(a) + 1 || 99) - (order.indexOf(b) + 1 || 99);
  let confirm = $state(false);
  // The copies of the model files cannot be read: going on without them is a choice of its own (V1-BACK-09).
  let withoutModels = $state(false);
  const size = (/** @type {number} */ n) =>
    n > 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(n / 1e6))} MB`;
  /** @type {any} */
  let error = $state(null);
  let busy = $state(false);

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

  const list = () =>
    act(async () => {
      listing = (await call('POST', '/backups/list', { folder, credentials })).backups;
    });

  const check = () =>
    act(async () => {
      checked = await call('POST', '/restore/check', { folder, name, passphrase, credentials });
      hostnames = { ...checked.hostnames };
      confirm = false;
      withoutModels = false;
    });

  const restore = () =>
    act(async () => {
      /** @type {Record<string, string>} */
      const changed = {};
      for (const [role, value] of Object.entries(hostnames)) {
        if (value && value !== checked.hostnames[role]) changed[role] = value;
      }
      const body = { folder, name, passphrase, hostnames: changed, confirm, credentials };
      await callAndReapply('/restore', { ...body, without_models: withoutModels });
      passphrase = '';
      await goto(`${base}/`);
    });
</script>

<div class="head">
  <p class="eyebrow">Restore</p>
  <h2 class="title">Restore from a backup</h2>
  <p class="lede">
    Restoring brings back the hub's data, sign-in and settings from a backup the installer made. If the hub
    moves to a new name, give it below: the installer updates everything that uses the name and asks you to
    check sign-in again. <a href={`${base}/`}>Back to the installation</a>
  </p>
</div>

<div class="body scroll">
  {#if error}<ErrorBox {error} />{/if}

  <form
    class="panel"
    onsubmit={(e) => {
      e.preventDefault();
      check();
    }}
  >
    <div class="folder-line">
      <div class="field">
        <label for="restore-folder">Where the backup is</label>
        <input id="restore-folder" bind:value={folder} required placeholder="/srv/artisanhub-backups" />
        <p class="help">
          A folder on this machine, an S3-compatible bucket such as s3://my-bucket/openprinthq, or an SFTP
          server such as sftp://user@backup.example.com:22/openprinthq.
        </p>
      </div>
      <button type="button" class="secondary" disabled={busy || !folder} onclick={list}
        >List the backups there</button
      >
    </div>
    {#if kind === 's3'}
      <div class="fields" data-testid="restore-s3">
        <div class="field">
          <label for="restore-access">S3 access key</label>
          <input id="restore-access" type="password" autocomplete="off" bind:value={credentials.access_key} />
        </div>
        <div class="field">
          <label for="restore-secret">S3 secret key</label>
          <input id="restore-secret" type="password" autocomplete="off" bind:value={credentials.secret_key} />
        </div>
      </div>
    {:else if kind === 'sftp'}
      <div class="fields" data-testid="restore-sftp">
        <div class="field">
          <label for="restore-password">SFTP password</label>
          <input id="restore-password" type="password" autocomplete="off" bind:value={credentials.password} />
        </div>
      </div>
    {/if}
    {#if listing}
      <fieldset>
        <legend class="label">Backups in the folder</legend>
        <div class="options">
          {#each listing as b (b.name)}
            <div class="option">
              <input type="radio" id={`b-${b.name}`} name="backup" value={b.name} bind:group={name} />
              <label for={`b-${b.name}`}>{b.name}</label>
            </div>
          {:else}
            <p class="body-2">No backups there.</p>
          {/each}
        </div>
      </fieldset>
    {/if}
    <div class="fields">
      <div class="field">
        <label for="restore-name">Backup file name</label>
        <input id="restore-name" bind:value={name} required placeholder="artisanhub-...ahbackup" />
      </div>
      <div class="field">
        <label for="restore-passphrase">Backup passphrase</label>
        <input id="restore-passphrase" type="password" autocomplete="off" bind:value={passphrase} required />
      </div>
    </div>
    <div class="actions">
      <button type="submit" disabled={busy}>Check the backup</button>
      {#if busy}<span class="body-2" role="status"
          >Working. A large backup takes several minutes to open.</span
        >{/if}
    </div>
  </form>

  {#if checked}
    <section class="panel" aria-labelledby="checked-title" data-testid="restore-check">
      <h3 class="panel-title" id="checked-title">This backup</h3>
      <p class="body-2">
        Made {made(checked.created)}, {checked.tier === 'full'
          ? "with the hub's databases, pictures, timelapses and settings"
          : 'databases only'}.
      </p>
      <p class="body-2" data-testid="model-files">
        {#if checked.models}
          The model files (STL, 3MF, G-code) come back too: {checked.models.files.toLocaleString()} files,
          {size(checked.models.size)}, from the copy of {made(checked.models.at)}. Files added here since
          stay.
        {:else if checked.model_files === 'restored'}
          It also holds the model files (STL, 3MF and the like), which come back too.
        {:else if checked.model_files === 'kept'}
          It does not hold the model files (STL, 3MF and the like). The ones on this machine stay as they are.
        {:else}
          <strong>It does not hold the model files</strong> (STL, 3MF and the like). Every model will be listed,
          but its files can't be opened, downloaded or sliced until you add them again.
        {/if}
      </p>
      {#if checked.models_error}
        <ErrorBox error={checked.models_error} />
        <div class="option">
          <input type="checkbox" class="toggle" id="without-models" bind:checked={withoutModels} />
          <label for="without-models">Restore without bringing the model files back</label>
        </div>
      {/if}
      <form
        onsubmit={(e) => {
          e.preventDefault();
          restore();
        }}
      >
        {#if Object.keys(hostnames).length}
          <div class="fields">
            {#each Object.keys(hostnames).sort(hubFirst) as role (role)}
              <div class="field">
                <label for={`host-${role}`}
                  >{role === 'hub' ? "The hub's name" : role === 'store' ? "The store's name" : role}</label
                >
                <input id={`host-${role}`} bind:value={hostnames[role]} required />
              </div>
            {/each}
          </div>
        {/if}
        {#if checked.replaces.length}
          <div class="banner warning" role="alert" data-testid="replaces">
            <Icon name="warning" size={22} />
            <div class="warning-body">
              <p>
                Restoring puts this installation back as it was when the backup was made. What was added since
                is lost and cannot be recovered. This is removed and made again from the backup:
              </p>
              <ul class="plain">
                {#each checked.replaces as item (item)}<li><code>{item}</code></li>{/each}
              </ul>
              {#if checked.keeps?.length}
                <p>This stays as it is, because the backup does not hold it:</p>
                <ul class="plain" data-testid="keeps">
                  {#each checked.keeps as item (item)}<li><code>volume {item}</code></li>{/each}
                </ul>
              {/if}
              <div class="option">
                <input type="checkbox" class="toggle" id="confirm" bind:checked={confirm} required />
                <label for="confirm">Replace everything listed above</label>
              </div>
            </div>
          </div>
        {/if}
        <div class="actions">
          <button
            type="submit"
            class={checked.replaces.length ? 'danger' : ''}
            disabled={busy ||
              (checked.replaces.length > 0 && !confirm) ||
              (checked.models_error && !withoutModels)}>Restore</button
          >
        </div>
      </form>
    </section>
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
  form {
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .folder-line {
    display: flex;
    flex-wrap: wrap;
    align-items: flex-end;
    gap: 12px;
  }
  .folder-line .field {
    flex: 0 1 34rem;
  }
  .fields {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
    gap: 12px 16px;
  }
  legend {
    margin-bottom: 8px;
  }
  .warning-body {
    display: flex;
    flex-direction: column;
    gap: 10px;
    min-width: 0;
  }
</style>
