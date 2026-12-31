<script>
  import { base } from '#lib/base.js';
  // One guide-and-verify step: what to do and why, where, any download, the fields it needs, and a verify
  // button. A failed check shows the catalogue message and what to check (V1-UI-02).
  import ErrorBox from './ErrorBox.svelte';
  import Icon from './Icon.svelte';
  import { ApiError, runAction } from './api.js';
  import { tone } from './shell.svelte.js';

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

  // A step's action, such as asking for the one-time link where the owner chooses the password of their login. The
  // link opens in a new tab and is also shown with a copy button, since a browser can block the tab.
  /** @type {{ link?: string, expires_in_minutes?: number, key?: string, hub?: string } | null} */
  let actionResult = $state(null);
  /** @type {any} */
  let actionError = $state(null);
  let actionBusy = $state(false);
  let copied = $state(false);

  async function act() {
    actionBusy = true;
    actionError = null;
    copied = false;
    try {
      actionResult = await runAction(step.action.path);
      if (actionResult?.link) window.open(actionResult.link, '_blank', 'noopener,noreferrer');
    } catch (e) {
      actionResult = null;
      actionError = e instanceof ApiError ? e.error : { code: 'MANAGER_UNREACHABLE', message: String(e) };
    } finally {
      actionBusy = false;
    }
  }

  let keyCopied = $state(false);
  async function copyKey() {
    if (!actionResult?.key) return;
    try {
      await navigator.clipboard.writeText(actionResult.key);
      keyCopied = true;
    } catch {
      keyCopied = false;
    }
  }
  let commandCopied = $state(false);
  async function copyCommand() {
    if (!actionResult?.command) return;
    try {
      await navigator.clipboard.writeText(actionResult.command);
      commandCopied = true;
    } catch {
      commandCopied = false;
    }
  }
  // One command for each kind of computer (V2-LINK-04).
  let wayCopied = $state('');
  async function copyWay(/** @type {{ id: string, command: string }} */ way) {
    try {
      await navigator.clipboard.writeText(way.command);
      wayCopied = way.id;
    } catch {
      wayCopied = '';
    }
  }
  // A companion's step passes on its own: once its key is shown, it is checked every 15 seconds until the
  // hub reports the key's first use (V2-ADD-02).
  $effect(() => {
    if (!actionResult?.key || step.result?.status === 'passed') return;
    const timer = setInterval(() => {
      if (!busy) onverify(step.id, {});
    }, 15000);
    return () => clearInterval(timer);
  });
  // A step waiting on something outside, such as Resend verifying a domain, says how often to check again;
  // the card counts down to each check and makes it on its own, for up to ten minutes (B21). It needs the
  // fields the owner filled in, so after a reload it waits for the button.
  const RECHECK_FOR_MS = 10 * 60 * 1000;
  const recheckEvery = $derived(
    status === 'failed' && Number(step.show?.recheck_seconds) > 0 ? Number(step.show.recheck_seconds) : 0,
  );
  const recheckReady = $derived(
    step.collect.every(
      (/** @type {any} */ f) => !f.required || f.kind === 'secret' || String(values[f.name] ?? '').trim(),
    ),
  );
  let recheckLeft = $state(0);
  let rechecking = $state(false);
  let recheckGaveUp = $state(false);
  let recheckSince = 0;
  $effect(() => {
    const every = recheckEvery;
    void step.result?.at; // each new result starts the count again
    if (!every || !recheckReady) {
      if (!every) recheckSince = 0;
      recheckGaveUp = false;
      return;
    }
    if (!recheckSince) recheckSince = Date.now();
    if (Date.now() - recheckSince >= RECHECK_FOR_MS) {
      recheckGaveUp = true;
      return;
    }
    recheckGaveUp = false;
    recheckLeft = every;
    const timer = setInterval(() => {
      if (busy || rechecking) return;
      recheckLeft = Math.max(0, recheckLeft - 1);
      if (recheckLeft > 0) return;
      if (Date.now() - recheckSince >= RECHECK_FOR_MS) {
        recheckGaveUp = true;
        clearInterval(timer);
        return;
      }
      rechecking = true;
      // Secrets are not in the page any more; the manager uses the key it kept.
      Promise.resolve(onverify(step.id, { ...values })).finally(() => {
        rechecking = false;
        recheckLeft = every;
      });
    }, 1000);
    return () => clearInterval(timer);
  });

  async function copyLink() {
    if (!actionResult?.link) return;
    try {
      await navigator.clipboard.writeText(actionResult.link);
      copied = true;
    } catch {
      // Without clipboard access the link stays selectable in the field.
      copied = false;
    }
  }

  // A step that passed with a warning says so on its chip too, not only in the box below it (B3).
  const status = $derived(
    step.result?.status === 'passed' && step.result?.warning ? 'warning' : (step.result?.status ?? 'pending'),
  );
  const label = {
    passed: 'Passed',
    warning: 'Warning',
    failed: 'Not yet',
    deferred: 'Left for later',
    pending: 'To do',
  };
</script>

<section class="panel step" aria-labelledby={id('title')} data-step={step.id}>
  <header>
    <h3 class="panel-title" id={id('title')}>{step.title}</h3>
    <span class="chip {tone(status)}" data-testid="step-status"
      >{#if status === 'passed'}<Icon name="check" size={12} />{/if}{label[status] ?? status}</span
    >
  </header>
  {#if step.rerun_note}
    <p class="banner" data-testid="step-rerun-note">
      <Icon name="warning" size={18} /><span>{step.rerun_note}</span>
    </p>
  {/if}
  <p class="explain">{step.explain}</p>
  {#if step.act.link || step.act.download || step.downloads?.length}
    <ul class="links">
      {#if step.act.link}
        <li>
          <a href={step.act.link} target="_blank" rel="noopener noreferrer"
            >{step.act.link_label || step.act.link}</a
          >
        </li>
      {/if}
      {#if step.act.download}
        <li>
          <a href={`${base}/api/v1/install/${step.act.download}`} download
            >{step.act.download_label || 'Download'}</a
          >
        </li>
      {/if}
      {#each step.downloads ?? [] as d (d.path)}
        <li><a href={`${base}/api/v1/install/${d.path}`} download>{d.label}</a></li>
      {/each}
    </ul>
  {/if}
  {#if step.action}
    <div class="step-action" data-testid="step-action">
      <div class="actions">
        <button
          type="button"
          class="secondary sm"
          data-testid="step-action-button"
          disabled={actionBusy}
          onclick={act}>{step.action.label}</button
        >
      </div>
      {#if actionResult?.link}
        <div class="field">
          <label for={id('action-link')}
            >If no new tab opened, open this link{actionResult.expires_in_minutes
              ? `. It works once, for ${actionResult.expires_in_minutes} minutes.`
              : '.'}</label
          >
          <div class="link-line">
            <input
              id={id('action-link')}
              data-testid="step-action-link"
              type="text"
              readonly
              value={actionResult.link}
              onfocus={(e) => e.currentTarget.select()}
            />
            <button type="button" class="ghost sm" data-testid="step-action-copy" onclick={copyLink}
              >{copied ? 'Copied' : 'Copy link'}</button
            >
          </div>
        </div>
      {/if}
      {#if actionResult?.key}
        <div class="field" data-testid="step-action-key">
          <label for={id('action-key')}>{actionResult.key_label ?? 'The key, shown this once'}</label>
          <div class="link-line">
            <input
              id={id('action-key')}
              readonly
              value={actionResult.key}
              onfocus={(e) => e.currentTarget.select()}
            />
            <button type="button" class="ghost sm" data-testid="step-action-copy-key" onclick={copyKey}
              >{keyCopied ? 'Copied' : 'Copy key'}</button
            >
          </div>
          {#if actionResult.hub}<p class="help">The hub's address: <code>{actionResult.hub}</code></p>{/if}
        </div>
      {/if}
      {#each actionResult?.commands ?? [] as way (way.id)}
        <div class="field" data-testid={`step-command-${way.id}`}>
          <label for={id(`command-${way.id}`)}>{way.label}</label>
          <p class="help">{way.first}</p>
          <div class="link-line">
            <input
              id={id(`command-${way.id}`)}
              readonly
              value={way.command}
              onfocus={(e) => e.currentTarget.select()}
            />
            <button type="button" class="ghost sm" onclick={() => copyWay(way)}
              >{wayCopied === way.id ? 'Copied' : 'Copy command'}</button
            >
          </div>
        </div>
      {/each}
      {#if actionResult?.command && !actionResult.commands}
        <div class="field" data-testid="step-action-command">
          <label for={id('action-command')}
            >Or run this on a Linux machine with Docker at the printer site</label
          >
          <div class="link-line">
            <input
              id={id('action-command')}
              readonly
              value={actionResult.command}
              onfocus={(e) => e.currentTarget.select()}
            />
            <button
              type="button"
              class="ghost sm"
              data-testid="step-action-copy-command"
              onclick={copyCommand}>{commandCopied ? 'Copied' : 'Copy command'}</button
            >
          </div>
        </div>
      {/if}
      {#if step.action.note}<p class="help">{step.action.note}</p>{/if}
      {#if actionError}<ErrorBox error={actionError} />{/if}
    </div>
  {/if}
  {#if step.show?.records}
    <p class="body-2">Add these DNS records for the domain:</p>
    <pre data-testid="show-records">{step.show.records}</pre>
  {/if}
  {#if step.show?.command}
    <p class="body-2">Run this from a device outside your network:</p>
    <pre data-testid="show-command">{step.show.command}</pre>
    {#if step.show?.url}
      <p class="body-2">Or open this address on a phone with Wi-Fi off:</p>
      <pre data-testid="show-url">{step.show.url}</pre>
    {/if}
  {/if}
  <form onsubmit={verify}>
    {#if step.collect.length}
      <div class="fields">
        {#each step.collect as field (field.name)}
          {#if field.kind === 'bool'}
            <div class="field bool">
              <div class="bool-line">
                <input
                  id={id(field.name)}
                  class="toggle"
                  type="checkbox"
                  checked={values[field.name] === 'true'}
                  onchange={(e) => (values[field.name] = e.currentTarget.checked ? 'true' : 'false')}
                  aria-describedby={field.help ? id(`${field.name}-help`) : undefined}
                />
                <label for={id(field.name)}>{field.label}{field.required ? '' : ' (optional)'}</label>
              </div>
              {#if field.help}<p class="help" id={id(`${field.name}-help`)}>{field.help}</p>{/if}
            </div>
          {:else}
            <div class="field">
              <label for={id(field.name)}>{field.label}{field.required ? '' : ' (optional)'}</label>
              <input
                id={id(field.name)}
                type={field.kind === 'secret' ? 'password' : field.kind === 'url' ? 'url' : 'text'}
                autocomplete={field.kind === 'secret' ? 'new-password' : 'off'}
                required={field.required}
                bind:value={values[field.name]}
                aria-describedby={field.help ? id(`${field.name}-help`) : undefined}
              />
              {#if field.help}<p class="help" id={id(`${field.name}-help`)}>{field.help}</p>{/if}
            </div>
          {/if}
        {/each}
      </div>
    {/if}
    <p class="how">How it is checked: {step.verify_description}</p>
    <div class="actions">
      <button type="submit" class="sm" disabled={busy}
        >{status === 'passed' ? 'Check again' : 'Verify'}</button
      >
      {#if ondefer && step.deferrable && status !== 'passed'}
        <button type="button" class="ghost sm" disabled={busy} onclick={() => ondefer(step.id)}
          >Do this later</button
        >
      {/if}
    </div>
  </form>
  {#if recheckEvery && recheckReady}
    <p class="recheck muted" role="status" data-testid="recheck">
      {#if rechecking}Checking again now.{:else if recheckGaveUp}Stopped checking on its own after 10 minutes.
        Press Verify to check again.{:else}Checking again in {recheckLeft} s.{/if}
    </p>
  {/if}
  {#if step.result?.error}
    <ErrorBox error={{ ...step.result.error, detail: step.result.detail }} />
  {:else if step.result?.warning}
    <ErrorBox error={{ ...step.result.warning, detail: step.result.detail }} kind="warning" />
  {:else if status === 'passed' && step.result.detail}
    <p class="ok" role="status"><Icon name="check" size={14} />{step.result.detail}</p>
  {/if}
</section>

<style>
  .step {
    flex: none;
  }
  header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
  }
  .explain {
    white-space: pre-line;
    font-size: 14px;
    color: var(--text-2);
    max-width: 900px;
  }
  .links {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-wrap: wrap;
    gap: 6px 18px;
    font-size: 14px;
  }
  form {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .fields {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
    gap: 12px 16px;
  }
  .bool-line {
    display: flex;
    align-items: center;
    gap: 10px;
    min-height: 38px;
  }
  .bool-line label {
    font-size: 14px;
    color: var(--text);
  }
  .step-action {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .link-line {
    display: flex;
    gap: 8px;
    align-items: center;
  }
  .link-line input {
    flex: 1;
    min-width: 0;
  }
  .how {
    font-size: 12px;
    color: var(--text-2);
  }
  .ok {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 13px;
    color: var(--success-2);
  }
</style>
