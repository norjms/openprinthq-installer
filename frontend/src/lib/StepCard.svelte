<script>
  // One guide-and-verify step: what to do and why, where, any download, the fields it needs, and a verify
  // button. A failed check shows the catalogue message and what to check (V1-UI-02).
  import ErrorBox from './ErrorBox.svelte';

  /**
   * @type {{
   *   step: any,
   *   onverify: (id: string, values: Record<string, string>) => Promise<void>,
   *   ondefer?: (id: string) => Promise<void>,
   *   busy?: boolean,
   * }}
   */
  let { step, onverify, ondefer, busy = false } = $props();

  /** @type {Record<string, string>} */
  let values = $state({});
  const id = (/** @type {string} */ name) => `${step.id}-${name}`.replace(/[^a-zA-Z0-9-]/g, '-');

  $effect(() => {
    for (const field of step.collect) {
      if (values[field.name] === undefined) values[field.name] = field.default ?? '';
    }
  });

  async function verify(/** @type {SubmitEvent} */ event) {
    event.preventDefault();
    await onverify(step.id, { ...values });
    // Secrets are never kept in the page once used.
    for (const field of step.collect) if (field.kind === 'secret') values[field.name] = '';
  }

  const status = $derived(step.result?.status ?? 'pending');
  const label = { passed: 'Passed', failed: 'Not yet', deferred: 'Left for later', pending: 'To do' };
</script>

<section class="step" aria-labelledby={id('title')} data-step={step.id}>
  <header>
    <h3 id={id('title')}>{step.title}</h3>
    <span class="status {status}" data-testid="step-status">{label[status] ?? status}</span>
  </header>
  <p class="explain">{step.explain}</p>
  {#if step.act.link}
    <p>
      <a href={step.act.link} target="_blank" rel="noopener noreferrer"
        >{step.act.link_label || step.act.link}</a
      >
    </p>
  {/if}
  {#if step.act.download}
    <p>
      <a href={`/api/v1/install/${step.act.download}`} download>{step.act.download_label || 'Download'}</a>
    </p>
  {/if}
  {#if step.downloads?.length}
    <ul class="downloads">
      {#each step.downloads as d (d.path)}
        <li><a href={`/api/v1/install/${d.path}`} download>{d.label}</a></li>
      {/each}
    </ul>
  {/if}
  {#if step.show?.command}
    <p>Run this from a device outside your network:</p>
    <pre data-testid="show-command">{step.show.command}</pre>
  {/if}
  <form onsubmit={verify}>
    {#each step.collect as field (field.name)}
      <div class="field">
        <label for={id(field.name)}>{field.label}{field.required ? '' : ' (optional)'}</label>
        {#if field.kind === 'bool'}
          <input
            id={id(field.name)}
            type="checkbox"
            checked={values[field.name] === 'true'}
            onchange={(e) => (values[field.name] = e.currentTarget.checked ? 'true' : 'false')}
            aria-describedby={field.help ? id(`${field.name}-help`) : undefined}
          />
        {:else}
          <input
            id={id(field.name)}
            type={field.kind === 'secret' ? 'password' : field.kind === 'url' ? 'url' : 'text'}
            autocomplete={field.kind === 'secret' ? 'new-password' : 'off'}
            required={field.required}
            bind:value={values[field.name]}
            aria-describedby={field.help ? id(`${field.name}-help`) : undefined}
          />
        {/if}
        {#if field.help}<p class="help" id={id(`${field.name}-help`)}>{field.help}</p>{/if}
      </div>
    {/each}
    <p class="how">How it is checked: {step.verify_description}</p>
    <div class="actions">
      <button type="submit" disabled={busy}>{status === 'passed' ? 'Check again' : 'Verify'}</button>
      {#if ondefer && step.deferrable && status !== 'passed'}
        <button type="button" class="secondary" disabled={busy} onclick={() => ondefer(step.id)}
          >Do this later</button
        >
      {/if}
    </div>
  </form>
  {#if step.result?.error}
    <ErrorBox error={{ ...step.result.error, detail: step.result.detail }} />
  {:else if step.result?.warning}
    <ErrorBox error={{ ...step.result.warning, detail: step.result.detail }} kind="warning" />
  {:else if status === 'passed' && step.result.detail}
    <p class="ok" role="status">{step.result.detail}</p>
  {/if}
</section>

<style>
  .step {
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 1rem 1.25rem;
    margin: 1rem 0;
    background: var(--card);
  }
  header {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 1rem;
  }
  h3 {
    margin: 0 0 0.5rem;
  }
  .explain {
    white-space: pre-line;
  }
  .status {
    font-size: 0.85rem;
    padding: 0.1rem 0.5rem;
    border-radius: 999px;
    background: var(--muted-bg);
  }
  .status.passed {
    background: var(--good-bg);
  }
  .status.failed {
    background: var(--bad-bg);
  }
  .field {
    margin: 0.75rem 0;
  }
  .help,
  .how {
    font-size: 0.9rem;
    color: var(--muted);
    margin: 0.25rem 0;
  }
  .ok {
    color: var(--good);
  }
  pre {
    white-space: pre-wrap;
    word-break: break-all;
    background: var(--muted-bg);
    padding: 0.5rem;
  }
</style>
