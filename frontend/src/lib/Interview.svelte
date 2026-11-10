<script>
  // The interview, in its order: preflight, farm, access, components, steps, apply, summary (V1-UI-01).
  // Every screen reads the state the manager returns and changes it only through the install API.
  import { onDestroy, onMount, tick } from 'svelte';
  import { ApiError, getState, post, call } from './api.js';
  import ErrorBox from './ErrorBox.svelte';
  import StepCard from './StepCard.svelte';
  import Backups from './Backups.svelte';

  /** @type {any} */
  let st = $state(null);
  /** @type {any} */
  let error = $state(null);
  let busy = $state(false);
  /** @type {HTMLElement | undefined} */
  let heading = $state();

  const STAGE_TITLES = {
    preflight: 'Check this machine',
    farm: 'Print farm',
    access: 'How the hub is reached',
    components: 'Components',
    steps: 'Guide and verify',
    apply: 'Install',
    summary: 'Summary',
  };
  const CHOICE_LABELS = {
    have: 'I already run it',
    need: 'Install it for me',
    skip: 'Skip it',
  };

  /** @param {() => Promise<any>} fn */
  async function act(fn) {
    busy = true;
    try {
      const before = st?.stage;
      st = await fn();
      error = null;
      if (before && st.stage !== before) {
        await tick();
        heading?.focus();
      }
    } catch (e) {
      error = e instanceof ApiError ? e.error : { code: 'INTERNAL_ERROR', message: String(e) };
    } finally {
      busy = false;
    }
  }

  /** @type {ReturnType<typeof setInterval> | undefined} */
  let timer;
  onMount(() => {
    act(getState);
    timer = setInterval(async () => {
      const applying = st?.stage === 'apply' && !['failed', 'done'].includes(st?.apply?.state);
      const backingUp = st?.backup?.running;
      if ((applying || backingUp) && !busy) {
        try {
          const before = st.stage;
          st = await getState();
          if (before && st.stage !== before) {
            await tick();
            heading?.focus();
          }
        } catch {
          /* the next tick tries again */
        }
      }
    }, 1000);
  });
  onDestroy(() => clearInterval(timer));

  // Preflight
  let printer = $state('');

  // Farm and access
  let farm = $state('');
  let workspace = $state('');
  let away = $state('');
  let hostname = $state('');

  // Components
  /** @type {Record<string, any>} */
  let answers = $state({});

  $effect(() => {
    if (!st) return;
    if (!farm && st.farm.value) farm = st.farm.value;
    if (!workspace && st.farm.workspace_name) workspace = st.farm.workspace_name;
    if (!away && st.access.away_from_home !== null) away = String(st.access.away_from_home);
    if (!hostname && st.access.hub_hostname) hostname = st.access.hub_hostname;
    for (const q of st.components.questions) {
      if (!answers[q.name]) answers[q.name] = { choice: '', ...(st.components.answers[q.name] ?? {}) };
    }
  });

  function componentBody() {
    /** @type {Record<string, any>} */
    const out = {};
    for (const [name, a] of Object.entries(answers)) {
      /** @type {Record<string, any>} */
      const body = { choice: a.choice };
      if (name === 'database' && a.choice === 'have') body.method = a.method || 'adopt';
      if (name === 'auth' && a.choice === 'have') body.method = a.method || 'token';
      if (name === 'auth' && a.choice === 'need' && a.hostname) body.hostname = a.hostname;
      if (name === 'proxy' && a.choice === 'have' && a.hub_port) body.hub_port = Number(a.hub_port);
      out[name] = body;
    }
    return { answers: out };
  }

  const stageIndex = $derived(st ? st.stages.indexOf(st.stage) : 0);
  const beforeApply = $derived(st ? st.steps.filter((/** @type {any} */ s) => !s.after_apply) : []);
  const later = $derived(
    st ? st.steps.filter((/** @type {any} */ s) => st.pending.later.includes(s.id)) : [],
  );
  const passedLater = $derived(
    st
      ? st.steps.filter(
          (/** @type {any} */ s) => s.after_apply && s.result.status === 'passed' && !later.includes(s),
        )
      : [],
  );

  const verify = (/** @type {string} */ id, /** @type {Record<string, string>} */ values) =>
    act(() => post(`/steps/${encodeURIComponent(id)}/verify`, { values }));
  const defer = (/** @type {string} */ id) => act(() => post(`/steps/${encodeURIComponent(id)}/defer`));
  const back = (/** @type {string} */ stage) => act(() => post('/back', { stage }));
</script>

{#if st}
  <nav aria-label="Installation progress">
    <ol class="stages">
      {#each st.stages as stage, i (stage)}
        <li class:done={i < stageIndex} aria-current={stage === st.stage ? 'step' : undefined}>
          {#if i < stageIndex && !['apply', 'summary'].includes(st.stage)}
            <button type="button" class="link" onclick={() => back(stage)} disabled={busy}
              >{STAGE_TITLES[stage]}</button
            >
          {:else}
            <span>{STAGE_TITLES[stage]}</span>
          {/if}
        </li>
      {/each}
    </ol>
  </nav>

  <h2 tabindex="-1" bind:this={heading} data-testid="stage-heading">{STAGE_TITLES[st.stage]}</h2>

  {#if error}
    <ErrorBox {error} />
  {/if}

  {#if st.stage === 'preflight'}
    <p>
      The installer checks this machine first: Docker, disk space, memory, ports. Nothing is changed. <a
        href="/restore">Restoring from a backup instead?</a
      >
    </p>
    <form
      onsubmit={(e) => {
        e.preventDefault();
        act(() => post('/preflight', { printer_address: printer || null }));
      }}
    >
      <div class="field">
        <label for="printer">A printer's address, to check this machine can reach it (optional)</label>
        <input id="printer" bind:value={printer} placeholder="192.0.2.10:7125" />
      </div>
      <button type="submit" disabled={busy}>Run the checks</button>
    </form>
    {#if st.preflight.checks.length}
      <ul class="checks" aria-label="Checks">
        {#each st.preflight.checks as check (check.id)}
          <li data-check={check.id}>
            <span class="status {check.status}"
              >{check.status === 'passed'
                ? 'Passed'
                : check.status === 'failed'
                  ? 'Failed'
                  : check.status}</span
            >
            {check.title}
            {#if check.error}<ErrorBox error={{ ...check.error, detail: check.detail }} />{/if}
            {#if check.warning}<ErrorBox
                error={{ ...check.warning, detail: check.detail }}
                kind="warning"
              />{/if}
          </li>
        {/each}
      </ul>
      <button type="button" disabled={busy} onclick={() => act(() => post('/preflight/continue'))}
        >Continue</button
      >
    {/if}
  {:else if st.stage === 'farm'}
    <form
      onsubmit={(e) => {
        e.preventDefault();
        act(() => post('/farm', { farm, workspace_name: workspace }));
      }}
    >
      <fieldset disabled={st.farm.locked}>
        <legend>Which print farm runs your printers?</legend>
        {#each st.farm.choices as choice (choice)}
          <div>
            <input type="radio" id={`farm-${choice}`} name="farm" value={choice} bind:group={farm} required />
            <label for={`farm-${choice}`}>{choice === 'openprinthq' ? 'OpenPrintHQ' : 'Legacy farm'}</label>
          </div>
        {/each}
      </fieldset>
      <p>{st.farm.notes.permanent}</p>
      <p>{st.farm.notes.hosting}</p>
      <div class="field">
        <label for="workspace">Workspace name</label>
        <input id="workspace" bind:value={workspace} required maxlength="120" />
      </div>
      <button type="submit" disabled={busy}>Continue</button>
    </form>
  {:else if st.stage === 'access'}
    <form
      onsubmit={(e) => {
        e.preventDefault();
        act(() => post('/access', { away_from_home: away === 'true', hub_hostname: hostname }));
      }}
    >
      <fieldset>
        <legend>Where will people use the hub?</legend>
        <div>
          <input type="radio" id="away-false" name="away" value="false" bind:group={away} required />
          <label for="away-false">Only at home or in the workshop</label>
        </div>
        <div>
          <input type="radio" id="away-true" name="away" value="true" bind:group={away} />
          <label for="away-true">Away from home too, over the internet</label>
        </div>
      </fieldset>
      <div class="field">
        <label for="hostname">The hub's name</label>
        <input
          id="hostname"
          bind:value={hostname}
          required
          placeholder="hub.example.org"
          aria-describedby="hostname-help"
        />
        <p class="help" id="hostname-help">
          The name people type to open the hub. Away from home it must be a public name that points at this
          machine.
        </p>
      </div>
      <button type="submit" disabled={busy}>Continue</button>
    </form>
  {:else if st.stage === 'components'}
    <form
      onsubmit={(e) => {
        e.preventDefault();
        act(() => post('/components', componentBody()));
      }}
    >
      {#each st.components.questions as q (q.name)}
        {#if answers[q.name]}
          <fieldset data-component={q.name}>
            <legend>{q.title}</legend>
            {#each q.choices as choice (choice)}
              <div>
                <input
                  type="radio"
                  id={`${q.name}-${choice}`}
                  name={q.name}
                  value={choice}
                  bind:group={answers[q.name].choice}
                  required
                />
                <label for={`${q.name}-${choice}`}>{CHOICE_LABELS[choice]}</label>
              </div>
            {/each}
            {#if answers[q.name].choice === 'skip' && q.skip_consequence}
              <p class="note">{q.skip_consequence}</p>
            {/if}
            {#if q.name === 'database' && answers.database.choice === 'have'}
              <fieldset class="sub">
                <legend>How should the hub's database be made?</legend>
                <div>
                  <input
                    type="radio"
                    id="db-adopt"
                    name="db-method"
                    value="adopt"
                    bind:group={answers.database.method}
                    required
                  />
                  <label for="db-adopt"
                    >Give the installer an administrator login, used once and not kept</label
                  >
                </div>
                <div>
                  <input
                    type="radio"
                    id="db-manual"
                    name="db-method"
                    value="manual"
                    bind:group={answers.database.method}
                  />
                  <label for="db-manual">I will create the database myself</label>
                </div>
              </fieldset>
            {/if}
            {#if q.name === 'auth' && answers.auth.choice === 'have'}
              <fieldset class="sub">
                <legend>How should the hub's sign-in be set up in your Authentik?</legend>
                <div>
                  <input
                    type="radio"
                    id="auth-token"
                    name="auth-method"
                    value="token"
                    bind:group={answers.auth.method}
                    required
                  />
                  <label for="auth-token">With an API token, used once and not kept</label>
                </div>
                <div>
                  <input
                    type="radio"
                    id="auth-blueprint"
                    name="auth-method"
                    value="blueprint"
                    bind:group={answers.auth.method}
                  />
                  <label for="auth-blueprint">I will import a blueprint myself</label>
                </div>
              </fieldset>
            {/if}
            {#if q.name === 'auth' && answers.auth.choice === 'need'}
              <div class="field">
                <label for="auth-hostname">Authentik's name (optional)</label>
                <input id="auth-hostname" bind:value={answers.auth.hostname} placeholder="auth.example.org" />
              </div>
            {/if}
            {#if q.name === 'proxy' && answers.proxy.choice === 'have'}
              <div class="field">
                <label for="hub-port">Port on this machine your proxy reaches the hub at (optional)</label>
                <input
                  id="hub-port"
                  inputmode="numeric"
                  bind:value={answers.proxy.hub_port}
                  placeholder="8080"
                />
              </div>
            {/if}
          </fieldset>
        {/if}
      {/each}
      <button type="submit" disabled={busy}>Continue</button>
    </form>
  {:else if st.stage === 'steps'}
    {#if beforeApply.length}
      <p>Do each of these, then verify it here.</p>
      {#each beforeApply as step (step.id)}
        <StepCard {step} onverify={verify} ondefer={defer} {busy} />
      {/each}
    {:else}
      <p>Nothing to do by hand before installing.</p>
    {/if}
    {#if st.steps.some((/** @type {any} */ s) => s.after_apply)}
      <p>Once installed, the summary will ask you to check:</p>
      <ul>
        {#each st.steps.filter((/** @type {any} */ s) => s.after_apply) as s (s.id)}<li>{s.title}</li>{/each}
      </ul>
    {/if}
    {#if st.pending.blocking.length}
      <p data-testid="blocking">Still to do before installing: {st.pending.blocking.length} step(s).</p>
    {/if}
    <button
      type="button"
      disabled={busy || st.pending.blocking.length > 0}
      onclick={() => act(() => post('/apply'))}>Install</button
    >
  {:else if st.stage === 'apply'}
    {#if st.apply}
      <ol class="phases" aria-label="Installation phases" aria-live="polite">
        {#each st.apply.phases as phase (phase.id)}
          <li data-phase={phase.id} data-status={phase.status}>
            <span class="status {phase.status}">{phase.status}</span>
            {phase.title}
            {#if phase.error}<ErrorBox error={phase.error} />{/if}
          </li>
        {/each}
      </ol>
      {#if st.apply.state === 'failed'}
        <button type="button" disabled={busy} onclick={() => act(() => post('/apply'))}>Try again</button>
      {/if}
    {:else}
      <p>Starting...</p>
    {/if}
  {:else if st.stage === 'summary'}
    <p data-testid="installed">
      The hub is installed at <a href={`https://${st.access.hub_hostname}`}
        >https://{st.access.hub_hostname}</a
      >.
    </p>
    {#if st.tls?.mode === 'lan'}
      <section aria-labelledby="trust-title">
        <h3 id="trust-title">Trust this installation on your devices</h3>
        <p>
          The hub uses a certificate from this installation's own authority, limited to its own names. Install
          it on each device once: <a href="/api/v1/install/ca.crt" download>Download the certificate</a>.
        </p>
        {#each Object.entries(st.tls.trust_instructions) as [os, text] (os)}
          <details>
            <summary>{os}</summary>
            <p>{text}</p>
          </details>
        {/each}
      </section>
    {/if}
    <section aria-labelledby="pending-title">
      <h3 id="pending-title">Still to do</h3>
      {#if later.length}
        <p data-testid="pending-count">{later.length} step(s) left. Each can be done now or later.</p>
        {#each later as step (step.id)}
          <StepCard {step} onverify={verify} {busy} />
        {/each}
      {:else}
        <p data-testid="pending-count">Nothing. Everything is checked.</p>
      {/if}
      {#if passedLater.length}
        <details>
          <summary>Done</summary>
          <ul>
            {#each passedLater as s (s.id)}<li>{s.title}</li>{/each}
          </ul>
        </details>
      {/if}
    </section>
    {#if st.backup}
      <Backups backup={st.backup} {busy} {act} {call} />
    {/if}
  {/if}
{:else if error}
  <ErrorBox {error} />
{:else}
  <p>Loading...</p>
{/if}
