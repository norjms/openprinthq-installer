<script>
  // Backups on the summary: where they go, the last one, a backup now, and changing the folder after
  // install, moving the backups or leaving them (V1-BACK-03, V1-BACK-07).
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
      Backups start once you choose a folder and passphrase above, in "Choose where backups go".
    </p>
  {:else}
    <p class="body-2">
      Every night after {backup.schedule.hour}:00 to <code data-testid="backup-folder">{backup.folder}</code>,
      keeping the last {backup.schedule.keep_daily} days and {backup.schedule.keep_weekly} weeks.
    </p>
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
        act(() => withState(call('POST', '/backups/folder', { folder, move: move === 'move' })));
      }}
    >
      <h4>Change the backup folder</h4>
      <div class="field">
        <label for="new-folder">New folder on this machine</label>
        <input id="new-folder" bind:value={folder} required placeholder="/mnt/nas/openprinthq-backups" />
      </div>
      <fieldset>
        <legend class="label">The backups already made</legend>
        <div class="options">
          <div class="option">
            <input type="radio" id="move-yes" name="move" value="move" bind:group={move} required />
            <label for="move-yes">Move them to the new folder</label>
          </div>
          <div class="option">
            <input type="radio" id="move-no" name="move" value="leave" bind:group={move} />
            <label for="move-no">Leave them where they are</label>
          </div>
        </div>
      </fieldset>
      <div class="actions">
        <button type="submit" class="secondary sm" disabled={busy}>Change folder</button>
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
