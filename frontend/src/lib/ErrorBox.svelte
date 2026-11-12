<script>
  // A catalogue error: its message, what to check, and the detail tucked away (V1-UI-02, V1-DOC-02).
  import Icon from './Icon.svelte';

  /** @type {{ error: { code: string, message: string, check?: string[], detail?: string }, kind?: 'error' | 'warning' }} */
  let { error, kind = 'error' } = $props();
</script>

<div class="box {kind}" role={kind === 'error' ? 'alert' : 'status'} data-code={error.code}>
  <span class="icon"><Icon name={kind === 'error' ? 'alert' : 'warning'} size={20} /></span>
  <div class="content">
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
      <p class="detail">
        <code>{error.code}</code>{#if error.detail}: {error.detail}{/if}
      </p>
    </details>
  </div>
</div>

<style>
  .box {
    display: flex;
    gap: 12px;
    padding: 14px 18px;
    margin: 4px 0;
    border-radius: 18px;
    background: linear-gradient(rgba(230, 103, 103, 0.18), rgba(230, 103, 103, 0.18)), var(--chip-underlay);
    border: 1px solid rgba(230, 103, 103, 0.55);
    color: var(--text);
    font-size: 14px;
  }
  .box.warning {
    background: linear-gradient(rgba(255, 179, 138, 0.16), rgba(255, 179, 138, 0.16)), var(--chip-underlay);
    border-color: rgba(255, 179, 138, 0.55);
  }
  .icon {
    flex: none;
    display: flex;
    color: #ffb0b0;
    margin-top: 1px;
  }
  .warning .icon {
    color: var(--attention);
  }
  .content {
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .message {
    font-weight: 600;
  }
  .label {
    font-size: 12px;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--text-2);
  }
  ul {
    margin: 0 0 0 1.1em;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .detail {
    font-size: 13px;
    color: var(--text-2);
    word-break: break-word;
  }
</style>
