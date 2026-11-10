<script>
  // Restoring a backup: choose it, check it, change the names if the hub moves, and confirm anything it
  // would replace (V1-BACK-04, V1-BACK-06). The progress then shows on the installation page.
  import { goto } from '$app/navigation';
  import { ApiError, call } from './api.js';
  import ErrorBox from './ErrorBox.svelte';

  let folder = $state('');
  let name = $state('');
  let passphrase = $state('');
  /** @type {any[] | null} */
  let listing = $state(null);
  /** @type {any} */
  let checked = $state(null);
  /** @type {Record<string, string>} */
  let hostnames = $state({});
  let confirm = $state(false);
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
      listing = (await call('GET', `/backups/list?folder=${encodeURIComponent(folder)}`)).backups;
    });

  const check = () =>
    act(async () => {
      checked = await call('POST', '/restore/check', { folder, name, passphrase });
      hostnames = { ...checked.hostnames };
      confirm = false;
    });

  const restore = () =>
    act(async () => {
      /** @type {Record<string, string>} */
      const changed = {};
      for (const [role, value] of Object.entries(hostnames)) {
        if (value && value !== checked.hostnames[role]) changed[role] = value;
      }
      await call('POST', '/restore', { folder, name, passphrase, hostnames: changed, confirm });
      passphrase = '';
      await goto('/');
    });
</script>

<h2>Restore from a backup</h2>
<p>
  Restoring brings back the hub's data, sign-in and settings from a backup the installer made. If the hub
  moves to a new name, give it below: the installer updates everything that uses the name and asks you to
  check sign-in again. <a href="/">Back to the installation</a>
</p>

{#if error}<ErrorBox {error} />{/if}

<form
  onsubmit={(e) => {
    e.preventDefault();
    check();
  }}
>
  <div class="field">
    <label for="restore-folder">Folder on this machine holding the backup</label>
    <input id="restore-folder" bind:value={folder} required placeholder="/srv/artisanhub-backups" />
  </div>
  <button type="button" class="secondary" disabled={busy || !folder} onclick={list}
    >List the backups there</button
  >
  {#if listing}
    <fieldset>
      <legend>Backups in the folder</legend>
      {#each listing as b (b.name)}
        <div>
          <input type="radio" id={`b-${b.name}`} name="backup" value={b.name} bind:group={name} />
          <label for={`b-${b.name}`}>{b.name}</label>
        </div>
      {:else}
        <p>No backups there.</p>
      {/each}
    </fieldset>
  {/if}
  <div class="field">
    <label for="restore-name">Backup file name</label>
    <input id="restore-name" bind:value={name} required placeholder="artisanhub-...ahbackup" />
  </div>
  <div class="field">
    <label for="restore-passphrase">Backup passphrase</label>
    <input id="restore-passphrase" type="password" autocomplete="off" bind:value={passphrase} required />
  </div>
  <button type="submit" disabled={busy}>Check the backup</button>
</form>

{#if checked}
  <section aria-labelledby="checked-title" data-testid="restore-check">
    <h3 id="checked-title">This backup</h3>
    <p>Made {checked.created}, {checked.tier === 'full' ? "with the hub's files" : 'databases only'}.</p>
    <form
      onsubmit={(e) => {
        e.preventDefault();
        restore();
      }}
    >
      {#each Object.keys(hostnames) as role (role)}
        <div class="field">
          <label for={`host-${role}`}
            >{role === 'hub' ? "The hub's name" : role === 'auth' ? "Authentik's name" : role}</label
          >
          <input id={`host-${role}`} bind:value={hostnames[role]} required />
        </div>
      {/each}
      {#if checked.replaces.length}
        <div class="warning" role="alert" data-testid="replaces">
          <p>
            Restoring replaces this installation on this machine. Its data is removed and cannot be recovered:
          </p>
          <ul>
            {#each checked.replaces as item (item)}<li>{item}</li>{/each}
          </ul>
          <input type="checkbox" id="confirm" bind:checked={confirm} required />
          <label for="confirm">Replace everything listed above</label>
        </div>
      {/if}
      <button type="submit" disabled={busy || (checked.replaces.length > 0 && !confirm)}>Restore</button>
    </form>
  </section>
{/if}

<style>
  .warning {
    border-left: 4px solid var(--warn);
    background: var(--warn-bg);
    padding: 0.75rem 1rem;
    margin: 1rem 0;
  }
</style>
