<script>
  // Backups on the summary: where they go, what they hold, the last one, a backup now, and changing the place
  // after install, moving the backups or leaving them (V1-BACK-03, V1-BACK-07, V1-BACK-09).
  import ErrorBox from './ErrorBox.svelte';
  import Icon from './Icon.svelte';

  /**
   * @type {{
   *   backup: any,
   *   standby: any,
   *   busy: boolean,
   *   act: (fn: () => Promise<any>) => Promise<void>,
   *   call: (method: string, path: string, body?: unknown) => Promise<any>,
   * }}
   */
  let { backup, standby, busy, act, call } = $props();

  let folder = $state('');
  let move = $state('');
  let credentials = $state({ access_key: '', secret_key: '', password: '' });
  const kind = $derived(
    folder.trim().toLowerCase().startsWith('s3://')
      ? 's3'
      : folder.trim().toLowerCase().startsWith('sftp://')
        ? 'sftp'
        : 'folder',
  );
  const models = $derived(backup.models);
  const setModels = (/** @type {boolean} */ on) =>
    act(() => withState(call('POST', '/backups/models', { on })));
  const copied = (/** @type {{ files: number, size: number, at: string }} */ m) =>
    `${m.files.toLocaleString()} ${m.files === 1 ? 'file' : 'files'}, ${size(m.size)}, copied ${when(m.at)}.`;
  // "OrcaSlicer, Bambu Studio and LightBurn"
  const listed = (/** @type {string[]} */ names) =>
    names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names.at(-1)}` : names[0];
  /** @type {any[] | null} */
  let listing = $state(null);
  /** @type {any} */
  let listError = $state(null);

  const withState = async (/** @type {Promise<any>} */ pending) => {
    await pending;
    return call('GET', '/state');
  };

  async function list() {
    try {
      listing = (await call('GET', '/backups/list')).backups;
      listError = null;
    } catch (e) {
      listError = /** @type {any} */ (e).error;
    }
  }

  const when = (/** @type {string} */ iso) =>
    new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  // A standby tells of itself every few minutes; silent for three hours, it is said to be gone.
  const quiet = $derived(standby?.seen && Date.now() - new Date(standby.seen.at).getTime() > 3 * 3600 * 1000);
  const watch = (/** @type {boolean} */ on) => act(() => withState(call('POST', '/standby/watch', { on })));

  const size = (/** @type {number} */ n) =>
    n > 1e9
      ? `${(n / 1e9).toFixed(1)} GB`
      : n > 1e6
        ? `${(n / 1e6).toFixed(1)} MB`
        : `${Math.ceil(n / 1e3)} kB`;
</script>

<section class="panel backups" aria-labelledby="backups-title" data-testid="backups">
  <h3 class="panel-title" id="backups-title">Backups</h3>
  {#if !backup.set_up}
    <p class="body-2">
      Nothing is backed up yet. Backups start once you choose where they go and a passphrase, in "Choose where
      backups go" on the <a href="#overview">Overview</a>.
    </p>
  {:else}
    <p class="body-2">
      Every night after {backup.schedule.hour}:00 to <code data-testid="backup-folder">{backup.folder}</code>,
      keeping the last {backup.schedule.keep_daily} days and {backup.schedule.keep_weekly} weeks.
    </p>
    <div class="holds" data-testid="backup-holds">
      <h4>What a backup holds</h4>
      <ul class="rows">
        <li>
          <span class="what"
            ><b>The hub itself</b><span class="body-2"
              >Its databases, sign-ins, keys, pictures and timelapses{#if backup.apps.length}, and the
                settings of
                {listed(backup.apps)}{/if}.</span
            ></span
          >
          <span class="chip ok"><Icon name="check" size={12} />Always</span>
        </li>
        <li data-testid="backup-models">
          <span class="what"
            ><label for="backup-models-on"><b>Model files</b></label><span class="body-2"
              >{#if !models.on}Not backed up. If this machine's disk breaks, every model is still listed, but
                its STL, 3MF and G-code files are gone.{:else if backup.running?.models != null}Copying: {backup
                  .running.models}% done.{:else if models.last_success}{copied(
                  models.last_success,
                )}{:else}STL, 3MF and G-code. The next backup makes the first copy, which takes longest. After
                that only new and changed files are copied.{/if}</span
            ></span
          >
          <input
            type="checkbox"
            class="toggle"
            id="backup-models-on"
            checked={models.on}
            disabled={busy || !!backup.running}
            onchange={(e) => setModels(e.currentTarget.checked)}
          />
        </li>
      </ul>
      {#if models.on && models.last?.error}<ErrorBox error={models.last.error} />{/if}
    </div>
    {#if backup.running}
      <p role="status"><span class="chip live">A backup is running.</span></p>
    {:else if backup.last}
      {#if backup.last.state === 'done'}
        <p role="status" data-testid="backup-last" class="last">
          <span class="chip ok"><Icon name="check" size={12} />Done</span>
          <span>Last backup: {backup.last.name}, {size(backup.last.size)}.</span>
        </p>
        {#if backup.last.warning}<ErrorBox error={backup.last.warning} kind="warning" />{/if}
      {:else}
        <p data-testid="backup-last" class="last">
          <span class="chip bad">Failed</span><span>The last backup did not work.</span>
        </p>
        <ErrorBox error={backup.last.error} />
      {/if}
    {/if}
    <div class="actions">
      <button
        type="button"
        class="sm"
        disabled={busy || backup.running}
        onclick={() => act(() => withState(call('POST', '/backups', { tier: 'full' })))}>Back up now</button
      >
      <button type="button" class="secondary sm" onclick={list}>Show backups</button>
    </div>
    {#if listError}<ErrorBox error={listError} />{/if}
    {#if listing}
      <ul class="rows listing" aria-label="Backups in the folder">
        {#each listing as b (b.name)}<li>{b.name}, {size(b.size)}</li>{:else}<li>None yet.</li>{/each}
      </ul>
    {/if}
    <form
      class="change"
      onsubmit={(e) => {
        e.preventDefault();
        act(() => withState(call('POST', '/backups/folder', { folder, move: move === 'move', credentials })));
      }}
    >
      <h4>Change where backups go</h4>
      <div class="field">
        <label for="new-folder">New place</label>
        <input id="new-folder" bind:value={folder} required placeholder="/mnt/nas/openprinthq-backups" />
        <p class="help">
          A folder on this machine, an S3-compatible bucket such as s3://my-bucket/openprinthq, or an SFTP
          server such as sftp://user@backup.example.com:22/openprinthq.
        </p>
      </div>
      {#if kind === 's3'}
        <div class="fields" data-testid="folder-s3">
          <div class="field">
            <label for="new-access">S3 access key</label>
            <input id="new-access" type="password" autocomplete="off" bind:value={credentials.access_key} />
          </div>
          <div class="field">
            <label for="new-secret">S3 secret key</label>
            <input id="new-secret" type="password" autocomplete="off" bind:value={credentials.secret_key} />
          </div>
        </div>
      {:else if kind === 'sftp'}
        <div class="fields" data-testid="folder-sftp">
          <div class="field">
            <label for="new-password">SFTP password</label>
            <input id="new-password" type="password" autocomplete="off" bind:value={credentials.password} />
          </div>
        </div>
      {/if}
      {#if kind !== 'folder'}
        <p class="help">Leave the keys empty to use the ones the backups use now.</p>
      {/if}
      <fieldset>
        <legend class="label">The backups already made</legend>
        <div class="options">
          <div class="option">
            <input type="radio" id="move-yes" name="move" value="move" bind:group={move} required />
            <label for="move-yes">Move them to the new place, which can take a while</label>
          </div>
          <div class="option">
            <input type="radio" id="move-no" name="move" value="leave" bind:group={move} />
            <label for="move-no">Leave them where they are</label>
          </div>
        </div>
      </fieldset>
      <div class="actions">
        <button type="submit" class="secondary sm" disabled={busy}
          >{busy ? 'Working...' : 'Change place'}</button
        >
      </div>
    </form>
  {/if}
</section>

{#if backup.set_up}
  <section class="panel standby" aria-labelledby="standby-title" data-testid="standby-main">
    <h3 class="panel-title" id="standby-title">Standby server</h3>
    {#if standby?.watch}
      <p class="body-2">
        The databases are also copied every hour, so a second machine can run this hub if this one breaks.
      </p>
      <p class="last" role="status" data-testid="standby-seen">
        {#if !standby.seen}
          <span class="chip">No standby server yet</span>
          <span
            >On the second machine, choose "Make this a standby server instead" on the installer's first page.</span
          >
        {:else if quiet}
          <span class="chip bad">Not heard from</span>
          <span>{standby.seen.name} last looked for a copy on {when(standby.seen.at)}.</span>
        {:else if standby.seen.ready && !standby.seen.error}
          <span class="chip ok"><Icon name="check" size={12} />Ready</span>
          <span>{standby.seen.name} has the copy of {when(standby.seen.made)}.</span>
        {:else}
          <span class="chip warn">Not ready</span>
          <span>{standby.seen.name} is getting its copy. Its own page says how far it is.</span>
        {/if}
      </p>
      {#if standby.error}<ErrorBox error={standby.error} kind="warning" />{/if}
      <div class="actions">
        <button type="button" class="ghost sm" disabled={busy} onclick={() => watch(false)}
          >Stop keeping one ready</button
        >
      </div>
    {:else}
      <p class="body-2">
        A second machine can keep a current copy of this hub and take over with one press if this one breaks.
        You don’t need one. It reaches the same backup place, so that has to be somewhere both machines can
        use, not a folder on this machine's own disk.
      </p>
      <div class="actions">
        <button type="button" class="secondary sm" disabled={busy} onclick={() => watch(true)}
          >Keep a standby server ready</button
        >
      </div>
    {/if}
  </section>
{/if}

<style>
  .backups,
  .standby {
    flex: none;
  }
  .standby {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .last {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px 10px;
    font-size: 14px;
  }
  .listing {
    font-size: 13px;
  }
  .holds {
    display: flex;
    flex-direction: column;
    gap: 4px;
    margin: 14px 0;
  }
  .holds li {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    padding: 10px 0;
  }
  .holds .chip,
  .holds input {
    flex: none;
  }
  .what {
    display: flex;
    flex-direction: column;
    gap: 2px;
    min-width: 0;
  }
  .fields {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
    gap: 12px 16px;
  }
  .listing li {
    padding: 6px 0;
  }
  .change {
    display: flex;
    flex-direction: column;
    gap: 12px;
    padding-top: 14px;
    margin-top: 4px;
    border-top: 1px solid var(--row-line);
  }
  h4 {
    font-size: 15px;
    font-weight: 600;
  }
  legend {
    margin-bottom: 8px;
  }
</style>
