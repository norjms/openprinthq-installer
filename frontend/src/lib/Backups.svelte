<script>
  // Backups on the summary: where they go, the last one, a backup now, and changing the folder after
  // install, moving the backups or leaving them (V1-BACK-03, V1-BACK-07).
  import ErrorBox from './ErrorBox.svelte';

  /**
   * @type {{
   *   backup: any,
   *   busy: boolean,
   *   act: (fn: () => Promise<any>) => Promise<void>,
   *   call: (method: string, path: string, body?: unknown) => Promise<any>,
   * }}
   */
  let { backup, busy, act, call } = $props();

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

  const size = (/** @type {number} */ n) =>
    n > 1e9
      ? `${(n / 1e9).toFixed(1)} GB`
      : n > 1e6
        ? `${(n / 1e6).toFixed(1)} MB`
        : `${Math.ceil(n / 1e3)} kB`;
</script>

<section aria-labelledby="backups-title" data-testid="backups">
  <h3 id="backups-title">Backups</h3>
  {#if !backup.set_up}
    <p>Backups start once you choose a folder and passphrase above, in "Choose where backups go".</p>
  {:else}
    <p>
      Every night after {backup.schedule.hour}:00 to <code data-testid="backup-folder">{backup.folder}</code>,
      keeping the last {backup.schedule.keep_daily} days and {backup.schedule.keep_weekly} weeks.
    </p>
    {#if backup.running}
      <p role="status">A backup is running.</p>
    {:else if backup.last}
      {#if backup.last.state === 'done'}
        <p role="status" data-testid="backup-last">
          Last backup: {backup.last.name}, {size(backup.last.size)}.
        </p>
        {#if backup.last.warning}<ErrorBox error={backup.last.warning} kind="warning" />{/if}
      {:else}
        <p data-testid="backup-last">The last backup did not work.</p>
        <ErrorBox error={backup.last.error} />
      {/if}
    {/if}
    <button
      type="button"
      disabled={busy || backup.running}
      onclick={() => act(() => withState(call('POST', '/backups', { tier: 'full' })))}>Back up now</button
    >
    <button type="button" class="secondary" onclick={list}>Show backups</button>
    {#if listError}<ErrorBox error={listError} />{/if}
    {#if listing}
      <ul aria-label="Backups in the folder">
        {#each listing as b (b.name)}<li>{b.name}, {size(b.size)}</li>{:else}<li>None yet.</li>{/each}
      </ul>
    {/if}
    <form
      onsubmit={(e) => {
        e.preventDefault();
        act(() => withState(call('POST', '/backups/folder', { folder, move: move === 'move' })));
      }}
    >
      <h4>Change the backup folder</h4>
      <div class="field">
        <label for="new-folder">New folder on this machine</label>
        <input id="new-folder" bind:value={folder} required placeholder="/mnt/nas/artisanhub-backups" />
      </div>
      <fieldset>
        <legend>The backups already made</legend>
        <div>
          <input type="radio" id="move-yes" name="move" value="move" bind:group={move} required />
          <label for="move-yes">Move them to the new folder</label>
        </div>
        <div>
          <input type="radio" id="move-no" name="move" value="leave" bind:group={move} />
          <label for="move-no">Leave them where they are</label>
        </div>
      </fieldset>
      <button type="submit" disabled={busy}>Change folder</button>
    </form>
  {/if}
</section>
