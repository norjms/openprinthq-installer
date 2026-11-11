<script>
  // A catalogue error: its message, what to check, and the detail tucked away (V1-UI-02, V1-DOC-02).
  /** @type {{ error: { code: string, message: string, check?: string[], detail?: string }, kind?: 'error' | 'warning' }} */
  let { error, kind = 'error' } = $props();
</script>

<div class="box {kind}" role={kind === 'error' ? 'alert' : 'status'} data-code={error.code}>
  <p class="message">{error.message}</p>
  {#if error.check?.length}
    <p class="label">What to check</p>
    <ul>
      {#each error.check as item, i (i)}
        <li>{item}</li>
      {/each}
    </ul>
  {/if}
  <details>
    <summary>Details</summary>
    <p>
      <code>{error.code}</code>{#if error.detail}: {error.detail}{/if}
    </p>
  </details>
</div>

<style>
  .box {
    border-left: 4px solid var(--bad);
    background: var(--bad-bg);
    padding: 0.75rem 1rem;
    margin: 0.75rem 0;
    border-radius: 4px;
  }
  .box.warning {
    border-color: var(--warn);
    background: var(--warn-bg);
  }
  .message {
    font-weight: 600;
    margin: 0 0 0.5rem;
  }
  .label {
    margin: 0.25rem 0;
  }
  ul {
    margin: 0 0 0.5rem 1.25rem;
    padding: 0;
  }
  details {
    font-size: 0.9rem;
  }
</style>
