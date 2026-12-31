<script>
  import { base } from '#lib/base.js';
  // The interview, in its order: access, preflight, components, steps, apply, summary (V1-UI-01; B34).
  // Every screen reads the state the manager returns and changes it only through the install API.
  import { goto } from '$app/navigation';
  import { onDestroy, onMount, tick } from 'svelte';
  import { ApiError, getState, post, call } from './api.js';
  import { shell, tone } from './shell.svelte.js';
  import ErrorBox from './ErrorBox.svelte';
  import StepCard from './StepCard.svelte';
  import StoreUpdates from './StoreUpdates.svelte';
  import Machine from './Machine.svelte';
  import OrcaSlicerUpdate from './OrcaSlicerUpdate.svelte';
  import Backups from './Backups.svelte';
  import HubName from './HubName.svelte';
  import OrcaDesktops from './OrcaDesktops.svelte';
  import Crafts from './Crafts.svelte';
  import Apps from './Apps.svelte';
  import OrcaShares from './OrcaShares.svelte';
  import Printers from './Printers.svelte';
  import Express from './Express.svelte';
  import Icon from './Icon.svelte';

  /** @type {any} */
  let st = $state(null);
  /** @type {any} */
  let error = $state(null);
  let busy = $state(false);
  /** @type {HTMLElement | undefined} */
  let heading = $state();

  const STAGE_TITLES = {
    access: 'Your hub',
    preflight: 'Check this machine',
    components: 'Components',
    steps: 'Guide and verify',
    apply: 'Install',
    summary: 'Summary',
  };
  const SECTION_LEDES = /** @type {Record<string, string>} */ ({
    apps: 'The slicers and design apps people open in a browser tab, and the crafts the hub shows tools for.',
    printers: 'Printers the farm reaches on this network, and those on another network through Link.',
    companions: "The hub's companion apps, each connected with a key of its own.",
    store: "Updates for the store's WordPress and WooCommerce.",
    names: 'How devices on your network find the hub and trust its certificate.',
    backups: 'Backups of the installation, kept where you chose, and restoring from one.',
  });
  const STAGE_LEDES = {
    access: "Your shop's name, where people use the hub, and the name they type to open it.",
    components:
      'For each part the hub needs, choose whether you already run it or the installer installs it. If you are not sure, choose Install it for me.',
    apply: 'The installer is setting up the hub. This page follows along.',
  };
  const CHOICE_LABELS = {
    have: 'I already run it',
    need: 'Install it for me',
    skip: 'Skip it',
  };
  /** @type {Record<string, string>} */
  const REVIEW_CHOICES = {
    need: 'Installed for you',
    have: 'Yours, already running',
    skip: 'Skipped',
  };
  /** @type {Record<string, string>} */
  const OS_LABELS = {
    windows: 'Windows',
    macos: 'macOS',
    linux: 'Linux',
    ios: 'iPhone and iPad',
    android: 'Android',
  };

  /** @param {number} n @param {string} one @param {string} many */
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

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

  // The address the browser used to open the manager. The manager runs in a container and cannot see this
  // machine's address on the network, but the browser just reached it.
  let pageHost = $state('');

  // The installation finished while this page followed it, and the page may no longer ask (B45). It then says
  // so in place of the phases, which would keep it out of sight.
  let finished = $state(false);

  /** @type {ReturnType<typeof setInterval> | undefined} */
  let timer;
  onMount(() => {
    pageHost = window.location.hostname.replace(/^\[|\]$/g, '');
    act(getState).then(() => {
      // A standby server, or one whose hub another server runs, has a page of its own (V2-STBY-03).
      if (['standby', 'stopped'].includes(st?.standby?.role)) goto(`${base}/standby`);
    });
    timer = setInterval(async () => {
      nowMs = Date.now();
      // Follow until the stage itself moves on. The apply journal reads done a moment before the stage
      // becomes the summary, and stopping on that alone left the screen on Install for good.
      const applying = st?.stage === 'apply' && st?.apply?.state !== 'failed';
      const backingUp = st?.backup?.running;
      if ((applying || backingUp) && !busy && !finished) {
        try {
          const before = st.stage;
          st = await getState();
          if (before && st.stage !== before) {
            await tick();
            heading?.focus();
          }
        } catch (e) {
          // Finished: once the hub runs, this port closes to other computers (B45), so the page would stand
          // still at the last phase. Anything else, the next tick tries again.
          if (applying && e instanceof ApiError && e.error.code === 'INSTALLER_MOVED') {
            finished = true;
            await tick();
            heading?.focus();
          }
        }
      }
    }, 1000);
  });
  onDestroy(() => clearInterval(timer));

  // The content scrolls inside the card. While it overflows, a keyboard must be able to reach and scroll it
  // even when nothing in it takes focus, such as the install's progress list. While it fits, it is no tab
  // stop, so the keyboard goes straight to the first control.
  /** @type {HTMLElement | undefined} */
  let bodyEl = $state();
  let overflows = $state(false);
  const measure = () => {
    if (bodyEl) overflows = bodyEl.scrollHeight > bodyEl.clientHeight + 1;
  };
  $effect(() => {
    void st;
    tick().then(measure);
  });
  $effect(() => {
    if (!bodyEl) return;
    const watch = new ResizeObserver(measure);
    watch.observe(bodyEl);
    return () => watch.disconnect();
  });

  // The stage list goes in the page's left rail.
  $effect(() => {
    shell.rail = stagesRail;
    return () => {
      shell.rail = undefined;
    };
  });

  // Preflight
  let printer = $state('');

  // Access, or the express install on the same first page (B47)
  let mode = $state('steps');
  /** @type {string | null} */
  let expressStopped = $state(null);
  /** @param {Record<string, any>} body */
  function express(body) {
    expressStopped = null;
    act(async () => {
      try {
        const out = await post('/express', body);
        expressStopped = out.express?.stopped_at ?? null;
        return out;
      } catch (e) {
        // It stopped part way: the screens carry on from where the state is now.
        st = await getState();
        throw e;
      }
    });
  }
  let workspace = $state('');
  let away = $state('');
  let hostname = $state('');

  // Components
  /** @type {Record<string, any>} */
  let answers = $state({});
  // The desktop apps (OrcaSlicer and the others) whose owner chose who uses each desktop (V2-ORCA-09).
  /** @type {Record<string, boolean>} */
  let deskPicked = $state({});
  // The desktop apps' names, from the questions (V2-APPS-01).
  const desktopApps = $derived(
    new Set(
      (st?.components.questions ?? [])
        .filter((/** @type {any} */ q) => q.desktop)
        .map((/** @type {any} */ q) => q.name),
    ),
  );
  // The optional crafts chosen (V2-CRAFT-01), from what the installer has until changed here.
  /** @type {string[] | null} */
  let craftPicks = $state(null);
  // What may move between people's computers and the desktops (V2-APPS-09), from what the installer has.
  /** @type {string | null} */
  let filesPick = $state(null);
  const FILES_CHOICES = [
    [
      'both',
      'Upload and download (recommended)',
      'Bring models in from your computer and take sliced files and exports back out.',
    ],
    ['download', 'Download only', 'Take files out of the desktops, but not bring any in.'],
    ['upload', 'Upload only', 'Bring files in from your computer, but not take any out.'],
    [
      'off',
      'Off',
      'No file panel: files reach the desktops only from the hub, through the model library and Open in OrcaSlicer.',
    ],
  ];
  const anyDesktop = $derived(
    Object.entries(answers).some(([name, a]) => desktopApps.has(name) && a?.choice === 'need'),
  );

  $effect(() => {
    if (!st) return;
    if (!workspace && st.access.shop_name) workspace = st.access.shop_name;
    if (!away && st.access.away_from_home !== null) away = String(st.access.away_from_home);
    if (!hostname && st.access.hub_hostname) hostname = st.access.hub_hostname;
    if (filesPick === null && st.desktop_files) filesPick = st.desktop_files;
    if (craftPicks === null && st.components.crafts)
      craftPicks = st.components.crafts
        .filter((/** @type {any} */ c) => c.chosen)
        .map((/** @type {any} */ c) => c.name);
    for (const q of st.components.questions) {
      if (!answers[q.name]) answers[q.name] = { choice: '', ...(st.components.answers[q.name] ?? {}) };
      if (q.name === 'store') {
        // The shop's first settings, as a shop in the United States would have them, until changed.
        const a = answers.store;
        a.store_country ??= 'US';
        a.store_currency ??= 'USD';
        a.store_weight_unit ??= 'lbs';
        a.store_dimension_unit ??= 'in';
        a.store_public ??= true;
        // A public store goes through a Cloudflare Tunnel unless the owner forwards ports (V2-CF-06).
        a.store_tunnel ??= true;
      }
      if (q.desktop) {
        // A desktop for each person where the machine can run them (V2-ORCA-09), for every desktop app.
        // Until the owner picks one: what preflight found decides, once it has run.
        const saved = st.components.answers[q.name]?.orcaslicer_desktops;
        if (!deskPicked[q.name])
          answers[q.name].orcaslicer_desktops = saved ?? st.orcaslicer_desktops?.default ?? 'shared';
      }
    }
    // A question that is no longer asked is not answered.
    for (const name of Object.keys(answers)) {
      if (!st.components.questions.some((/** @type {any} */ q) => q.name === name)) delete answers[name];
    }
  });

  function componentBody() {
    /** @type {Record<string, any>} */
    const out = {};
    for (const [name, a] of Object.entries(answers)) {
      // The store left unanswered is no store, as before v2 asked about it.
      if (name === 'store' && !a.choice) continue;
      // Email left unanswered is not yet (V2-MAIL-01).
      if (name === 'mail' && !a.choice) continue;
      // A desktop app left unanswered is not installed (round 30, V2-APPS-01).
      if (desktopApps.has(name) && !a.choice) continue;
      /** @type {Record<string, any>} */
      const body = { choice: a.choice };
      if (name === 'database' && a.choice === 'have') body.method = a.method || 'adopt';
      if (name === 'proxy' && a.choice === 'have' && a.hub_port) body.hub_port = Number(a.hub_port);
      if (name === 'proxy' && a.choice === 'have' && a.ophq_port) body.ophq_port = Number(a.ophq_port);
      if (desktopApps.has(name) && a.choice === 'need') {
        body.orcaslicer_desktops = st.orcaslicer_desktops?.per_person_allowed
          ? a.orcaslicer_desktops || 'per-person'
          : 'shared';
      }
      if (name === 'store' && a.choice === 'need') {
        // The store the installer runs (V2-STORE-02): its own name and the shop's first settings.
        Object.assign(body, {
          hostname: (a.hostname || '').trim(),
          store_title: (a.store_title || '').trim(),
          store_email: (a.store_email || '').trim(),
          store_country: (a.store_country || 'US').trim().toUpperCase(),
          store_currency: (a.store_currency || 'USD').trim().toUpperCase(),
          store_weight_unit: a.store_weight_unit || 'lbs',
          store_dimension_unit: a.store_dimension_unit || 'in',
          store_taxes: Boolean(a.store_taxes),
          store_public: a.store_public !== false,
          store_tunnel: a.store_public !== false && a.store_tunnel !== false,
        });
      }
      out[name] = body;
    }
    return { answers: out, crafts: craftPicks ?? [], desktop_files: filesPick ?? 'both' };
  }

  const stageIndex = $derived(st ? st.stages.indexOf(st.stage) : 0);
  // Before any key: the outside accounts the choices need, made first (V2-OWNER-02).
  const showAccounts = $derived(st?.stage === 'steps' && st.accounts && !st.accounts.seen);
  // Also from an installation that failed, until the hub is set up: a wrong answer can be corrected.
  const canGoBack = $derived(!!st?.answers_open);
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
  /**
   * How far one install phase is, from 0 to 1, or null while it runs with nothing to measure (B10).
   * @param {any} phase
   */
  function phaseFraction(phase) {
    if (phase.status === 'done') return 1;
    const wait = waitTicking(phase);
    if (wait)
      return Math.max(phase.progress.fraction, wait.limit ? Math.min(wait.seconds / wait.limit, 1) : 0);
    if (phase.status === 'running') return phase.progress ? phase.progress.fraction : null;
    return phase.progress ? phase.progress.fraction : 0;
  }

  // A wait's seconds count on the screen every second, from the manager's last report and the time it
  // arrived, so they keep up with the clock between reports (B20).
  let nowMs = $state(Date.now());
  /** @type {Map<string, { key: string, at: number }>} */
  const waitArrived = new Map();
  $effect(() => {
    for (const p of st?.apply?.phases ?? []) {
      const w = p.status === 'running' ? p.progress?.wait : null;
      if (!w) {
        waitArrived.delete(p.id);
        continue;
      }
      const key = `${w.what}|${w.waited}`;
      if (waitArrived.get(p.id)?.key !== key) waitArrived.set(p.id, { key, at: Date.now() });
    }
  });
  /**
   * The running wait of a phase, with its seconds counted on to now, or null.
   * @param {any} phase
   * @returns {{ what: string, seconds: number, limit: number } | null}
   */
  function waitTicking(phase) {
    const w = phase.status === 'running' ? phase.progress?.wait : null;
    if (!w) return null;
    const arrived = waitArrived.get(phase.id);
    const since = arrived?.key === `${w.what}|${w.waited}` ? Math.max(0, nowMs - arrived.at) / 1000 : 0;
    return { what: w.what, seconds: w.waited + since, limit: w.limit };
  }
  /** @param {any} phase */
  function phaseDetail(phase) {
    const wait = waitTicking(phase);
    if (!wait) return phase.progress?.detail ?? '';
    return `Waiting for ${wait.what} to be ready: ${Math.floor(wait.seconds)} s so far, up to ${Math.round(wait.limit)} s`;
  }

  // The overall bar counts the running phase's own progress too (B10).
  const overall = $derived(
    st?.apply
      ? st.apply.phases.reduce(
          (/** @type {number} */ sum, /** @type {any} */ p) => sum + (phaseFraction(p) ?? 0),
          0,
        )
      : 0,
  );

  // A hub used only at home: the names it serves and the address devices must find them at.
  const servedNames = $derived.by(() => {
    /** @type {Record<string, string>} */
    const names = st ? (st.plan?.hostnames ?? st.access.hostnames ?? {}) : {};
    return [
      names.hub,
      ...Object.entries(names)
        .filter(([k]) => k !== 'hub')
        .map(([, v]) => v),
    ].filter(Boolean);
  });
  const proxyHere = $derived(st?.plan?.components?.proxy?.mode !== 'connect');
  const loopback = $derived(
    pageHost === 'localhost' || pageHost.startsWith('127.') || pageHost === '::1' || pageHost === '',
  );
  const hostIsIp = $derived(/^\d{1,3}(\.\d{1,3}){3}$/.test(pageHost) || pageHost.includes(':'));
  const address = $derived(proxyHere && hostIsIp && !loopback ? pageHost : 'ADDRESS');
  const hostsLines = $derived(servedNames.map((n) => `${address} ${n}`).join('\n'));

  let copied = $state(false);
  /** @param {string} text */
  async function copy(text) {
    const back = /** @type {HTMLElement | null} */ (document.activeElement);
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        // The manager is often opened over plain http on the network, where the clipboard API is missing.
        const area = document.createElement('textarea');
        area.value = text;
        area.setAttribute('readonly', '');
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        document.execCommand('copy');
        area.remove();
      }
      copied = true;
    } catch {
      copied = false;
    }
    back?.focus();
  }

  const ophqHelp = $derived(
    st?.access.farm_url
      ? `Installed as OpenPrintHQ Farm, part of OpenPrintHQ, at ${st.access.farm_url}.` +
          ' People sign in to it as they do to the hub.'
      : '',
  );

  // Once installed, this page is the installation's settings (one section at a time), not the installer.
  const managing = $derived(st?.stage === 'summary');
  $effect(() => {
    shell.managing = managing;
  });
  const namesHere = $derived(!!st && st.access?.away_from_home === false && servedNames.length > 0);
  const sections = $derived(
    !st
      ? []
      : [
          { id: 'overview', title: 'Overview', show: true, count: later.length },
          {
            id: 'apps',
            title: 'Apps and crafts',
            show: !!(st.apps?.length || st.components?.crafts || st.orcaslicer_desktops?.current),
          },
          { id: 'printers', title: 'Printers', show: !!(st.printer_sites?.length || st.printers_page) },
          { id: 'companions', title: 'Companions', show: !!st.companions?.length },
          { id: 'store', title: 'Store', show: !!st.store_updates },
          { id: 'names', title: 'Names and certificates', show: true },
          { id: 'backups', title: 'Backups', show: !!st.backup },
          { id: 'machine', title: 'This machine', show: true },
        ].filter((x) => x.show),
  );
  let section = $state('overview');
  $effect(() => {
    // A section named in the address opens it (#apps); one not shown here falls back to the overview.
    const want = (typeof location !== 'undefined' && location.hash.slice(1)) || section;
    if (sections.length) section = sections.some((x) => x.id === want) ? want : 'overview';
  });
  $effect(() => {
    // The browser's back and forward, or a link to another section, move the hash: follow it.
    const follow = () => {
      const want = location.hash.slice(1);
      if (sections.some((x) => x.id === want)) section = want;
    };
    addEventListener('hashchange', follow);
    return () => removeEventListener('hashchange', follow);
  });
  function openSection(/** @type {string} */ id) {
    section = id;
    history.replaceState(history.state, '', `#${id}`);
    bodyEl?.scrollTo?.({ top: 0 });
  }
  const sectionTitle = $derived(sections.find((x) => x.id === section)?.title ?? 'Overview');

  const verify = (/** @type {string} */ id, /** @type {Record<string, string>} */ values) =>
    act(() => post(`/steps/${encodeURIComponent(id)}/verify`, { values }));
  const defer = (/** @type {string} */ id) => act(() => post(`/steps/${encodeURIComponent(id)}/defer`));
  const back = (/** @type {string} */ stage) => act(() => post('/back', { stage }));
</script>

{#snippet updateReady()}
  <!-- B50: this installer's build, waiting to be applied to the installation. -->
  <section class="panel stack-sm" data-testid="update-ready" aria-labelledby="update-title">
    <h3 class="panel-title" id="update-title">An update is ready</h3>
    <p class="body-2">
      This installer has a newer build of your installation{st.update.changes
        ? `: ${plural(st.update.changes, 'part changes', 'parts change')}`
        : ''}. Applying it keeps your data, printers, files and certificates. Parts it replaces restart, so
      the hub may not answer for a few minutes.
    </p>
    <div class="actions">
      <button type="button" disabled={busy} onclick={() => act(() => post('/update'))}
        >Apply the update</button
      >
    </div>
  </section>
{/snippet}

{#snippet stagesRail()}
  {#if st && managing}
    <nav aria-label="Settings">
      <ul class="stages" data-testid="settings-nav">
        {#each sections as x (x.id)}
          <li class={{ current: x.id === section }}>
            <button
              type="button"
              class="stage"
              aria-current={x.id === section ? 'page' : undefined}
              onclick={() => openSection(x.id)}
              >{x.title}{#if x.count}<span class="chip warn count" aria-hidden="true">{x.count}</span
                >{/if}</button
            >
          </li>
        {/each}
      </ul>
    </nav>
  {:else if st}
    <nav aria-label="Installation progress">
      <ol class="stages">
        {#each st.stages as stage, i (stage)}
          <li
            class={{ done: i < stageIndex, current: stage === st.stage }}
            aria-current={stage === st.stage ? 'step' : undefined}
          >
            {#if i < stageIndex && canGoBack}
              <button type="button" class="stage" onclick={() => back(stage)} disabled={busy}
                ><span class="badge"><Icon name="check" size={14} /></span>{STAGE_TITLES[stage]}</button
              >
            {:else}
              <span class="stage"
                ><span class="badge"
                  >{#if i < stageIndex}<Icon name="check" size={14} />{:else}{i + 1}{/if}</span
                >{STAGE_TITLES[stage]}</span
              >
            {/if}
          </li>
        {/each}
      </ol>
    </nav>
  {/if}
{/snippet}

{#if st}
  <div class="head">
    <p class="eyebrow" data-testid="stage-eyebrow">
      {managing ? 'Settings' : `Step ${stageIndex + 1} of ${st.stages.length}`}
    </p>
    <h2 class="title" id="stage-title" tabindex="-1" bind:this={heading} data-testid="stage-heading">
      {managing ? sectionTitle : showAccounts ? 'Create these accounts first' : STAGE_TITLES[st.stage]}
    </h2>
    {#if st.stage === 'preflight'}
      <p class="lede" data-testid="preflight-lede">
        Now the installer checks this machine: the Docker Engine and Docker Compose versions, the processor
        type, free disk space, memory, and that ports 80 and 443 are free. Nothing is changed.
      </p>
    {:else if st.stage === 'access'}
      <p class="lede" data-testid="access-lede">
        {STAGE_LEDES.access} <a href={`${base}/restore`}>Restoring from a backup instead?</a>
        <a href={`${base}/standby`}>Make this a standby server instead</a>
      </p>
    {:else if showAccounts}
      <p class="lede" data-testid="accounts-lede">
        {st.accounts.needed.some((/** @type {any} */ a) => a.required)
          ? 'Your choices need these accounts outside the installer. Make them now: the next screen asks for their keys, then the installer sets everything up and connects it itself.'
          : 'Nothing outside the installer is needed. These are worth having; the next screen asks for your login and settings, then the installer sets everything up itself.'}
      </p>
    {:else if st.stage === 'steps'}
      <p class="lede">
        {beforeApply.length
          ? 'Everything the installer needs, asked now: give each one and verify it here. Then the installer sets everything up and connects it on its own.'
          : 'Nothing to do by hand before installing.'}
      </p>
    {:else if st.stage === 'summary' && section === 'overview'}
      <p class="lede" data-testid="installed">
        The hub is installed at <a href={`https://${st.access.hub_hostname}`}
          >https://{st.access.hub_hostname}</a
        >.
      </p>
    {:else if st.stage === 'summary'}
      <p class="lede">{SECTION_LEDES[section] ?? ''}</p>
    {:else if finished}
      <p class="lede">Everything is in place. This page has done its work and can be closed.</p>
    {:else if STAGE_LEDES[st.stage]}
      <p class="lede">{STAGE_LEDES[st.stage]}</p>
    {/if}
    {#if st.access?.name_warning && ['components', 'steps'].includes(st.stage)}
      <!-- Away from home, the hub's name has no DNS record yet (B11): said before the install, not after. -->
      <div data-testid="name-warning">
        <ErrorBox kind="warning" error={{ code: 'PROXY_NAME_NOT_FOUND', message: st.access.name_warning }} />
      </div>
    {/if}
  </div>

  <!-- Focusable only while it overflows (see `overflows`). -->
  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
  <div
    class="body scroll"
    role="region"
    aria-labelledby="stage-title"
    tabindex={overflows ? 0 : undefined}
    bind:this={bodyEl}
  >
    {#if error}
      <ErrorBox {error} />
    {/if}
    {#if expressStopped && st.stage === 'steps'}
      <div class="panel hint" data-testid="express-stopped">
        <Icon name="alert" size={20} />
        <p class="body-2">
          The express install stopped at
          <strong
            >{st.steps.find((/** @type {any} */ s) => s.id === expressStopped)?.title ??
              expressStopped}</strong
          >. Fix it below, then choose Install. Everything before it is done.
        </p>
      </div>
    {/if}

    {#if st.stage === 'preflight'}
      <form
        id="preflight-form"
        class="panel"
        onsubmit={(e) => {
          e.preventDefault();
          act(() => post('/preflight', { printer_address: printer || null }));
        }}
      >
        <div class="field">
          <label for="printer">A printer's address, to check this machine can reach it (optional)</label>
          <input id="printer" bind:value={printer} placeholder="192.0.2.10:7125" />
        </div>
      </form>
      {#if st.preflight.checks.length}
        <ul class="rows panel checks" aria-label="Checks">
          {#each st.preflight.checks as check (check.id)}
            {const shown = $derived(check.status === 'passed' && check.warning ? 'warning' : check.status)}
            <li data-check={check.id}>
              <div class="row-line">
                <div class="row-text">
                  <span class="row-title">{check.title}</span>
                  {#if check.detail}<span class="row-detail" data-testid="check-detail"
                      >{check.detail}{check.requirement ? `, ${check.requirement}` : ''}</span
                    >{/if}
                </div>
                <span class="chip {tone(shown)}" data-testid="check-status"
                  >{#if shown === 'passed'}<Icon name="check" size={12} />{/if}{shown === 'passed'
                    ? 'Passed'
                    : shown === 'warning'
                      ? 'Warning'
                      : shown === 'failed'
                        ? 'Failed'
                        : shown}</span
                >
              </div>
              {#if check.error}<ErrorBox error={{ ...check.error, detail: check.detail }} />{/if}
              {#if check.warning}<ErrorBox
                  error={{ ...check.warning, detail: check.detail }}
                  kind="warning"
                />{/if}
            </li>
          {/each}
        </ul>
        {#if st.preflight.checks.some((/** @type {any} */ c) => c.id === 'preflight.printer' && c.warning?.code === 'PRE_PRINTER_UNREACHABLE')}
          <!-- B33: printers on another network join through OpenPrintHQ Link, set up once the hub runs. -->
          <div class="panel hint" data-testid="link-offer">
            <Icon name="check" size={20} />
            <div class="stack-sm">
              <p class="body-2"><strong>Printers on another network?</strong></p>
              <p class="body-2">
                OpenPrintHQ Link connects printers on another network to this hub, such as printers at home
                while the hub runs in the cloud. You run it on one always-on machine near the printers, with
                Docker or on Windows; it connects out over HTTPS, so nothing changes on that network's router.
              </p>
              <p class="body-2">
                Carry on with the install. Afterwards, the step <strong
                  >Connect printers on another network</strong
                > gives you its download, a pairing code and the command to run, and lists the address to add each
                printer by.
              </p>
            </div>
          </div>
        {/if}
      {/if}
    {:else if st.stage === 'access'}
      <fieldset class="stack-sm" data-testid="install-mode">
        <legend class="panel-title">How do you want to install?</legend>
        <div class="choices">
          <div class="choice">
            <input type="radio" id="mode-express" name="mode" value="express" bind:group={mode} />
            <div class="choice-head">
              <label for="mode-express">Express: everything, from one page</label>
              <span class="dot" aria-hidden="true"></span>
            </div>
            <p class="help">Every part installed. One form asks for the names, your login and the keys.</p>
          </div>
          <div class="choice">
            <input type="radio" id="mode-steps" name="mode" value="steps" bind:group={mode} />
            <div class="choice-head">
              <label for="mode-steps">Step by step: choose each part</label>
              <span class="dot" aria-hidden="true"></span>
            </div>
            <p class="help">For a hub that uses a database, proxy or store you already run.</p>
          </div>
        </div>
      </fieldset>
      {#if mode === 'express'}
        <Express {st} onsubmit={express} />
      {:else}
        <form
          id="access-form"
          class="stack"
          onsubmit={(e) => {
            e.preventDefault();
            act(() =>
              post('/access', {
                away_from_home: away === 'true',
                hub_hostname: hostname,
                shop_name: workspace,
              }),
            );
          }}
        >
          <!-- The shop's name (B27, round 39): one installation is one team, so this is simply its name. -->
          <div class="field">
            <label for="shop-name">Your shop's name</label>
            <input
              id="shop-name"
              bind:value={workspace}
              required
              maxlength="120"
              autocomplete="organization"
              aria-describedby="shop-name-help"
            />
            <p class="help" id="shop-name-help">{st.access.shop_name_help}</p>
          </div>
          <fieldset class="stack-sm">
            <legend class="panel-title">Where will people use the hub?</legend>
            <div class="choices">
              <div class="choice">
                <input type="radio" id="away-false" name="away" value="false" bind:group={away} required />
                <div class="choice-head">
                  <label for="away-false">Only at home or in the workshop</label>
                  <span class="dot" aria-hidden="true"></span>
                </div>
              </div>
              <div class="choice">
                <input type="radio" id="away-true" name="away" value="true" bind:group={away} />
                <div class="choice-head">
                  <label for="away-true">Away from home too, over the internet</label>
                  <span class="dot" aria-hidden="true"></span>
                </div>
                <p class="help">
                  Your router has to send port 443 to this machine, so you need a public address. Mobile and
                  shared connections often have none.
                </p>
              </div>
            </div>
          </fieldset>
          <!-- B34: the domain's DNS on Cloudflare lets the installer make every record itself; said here, once. -->
          <div class="panel hint" data-testid="dns-help">
            <Icon name="check" size={20} />
            <div class="stack-sm">
              <p class="body-2"><strong>{st.access.dns_help.title}</strong></p>
              {#each st.access.dns_help.paragraphs as para (para)}
                <p class="body-2">{para}</p>
              {/each}
            </div>
          </div>
          <div class="field">
            <label for="hostname">The hub's name</label>
            <input
              id="hostname"
              bind:value={hostname}
              required
              placeholder={away === 'false' ? 'hub.home.arpa' : 'hub.example.org'}
              aria-describedby={away === 'false' ? 'hostname-help hostname-home' : 'hostname-help'}
            />
            <p class="help" id="hostname-help">
              The name people type to open the hub. Away from home it must be a public name that points at
              this machine.
            </p>
          </div>
          {#if away === 'false'}
            <div class="panel hint" data-testid="home-name-hint">
              <Icon name="alert" size={20} />
              <p class="body-2" id="hostname-home">
                Use a private name, such as hub.home.arpa or a name under a domain you own. No public DNS
                knows it, so each device that opens the hub must find this name at this machine. The summary
                shows how: a DNS entry on your router, or a line in each device's hosts file.
              </p>
            </div>
          {/if}
        </form>
      {/if}
    {:else if st.stage === 'components'}
      <form
        id="components-form"
        class="panel components"
        onsubmit={(e) => {
          e.preventDefault();
          act(() => post('/components', componentBody()));
        }}
      >
        {#if st.components.crafts && craftPicks}
          <!-- What the hub is for (V2-CRAFT-01): only the crafts chosen show in the hub. -->
          <fieldset class="component" data-testid="crafts">
            <legend class="component-title">What does your shop make?</legend>
            <p class="help component-about">
              3D printing is always part of the hub. Choose any other crafts your shop does, so the hub shows
              their tools; a craft you leave out never appears. You can change this after the install.
            </p>
            <div class="stack-sm">
              <label class="check"><input type="checkbox" checked disabled /> 3D Printing (always)</label>
              {#each st.components.crafts as c (c.name)}
                <label class="check">
                  <input type="checkbox" name="crafts" value={c.name} bind:group={craftPicks} />
                  <span><b>{c.title}</b>: {c.about}</span>
                </label>
              {/each}
            </div>
          </fieldset>
        {/if}
        {#each st.components.questions as q (q.name)}
          {#if answers[q.name]}
            <fieldset class="component" data-component={q.name}>
              <legend class="component-title">{q.title}</legend>
              {#if q.about}<p class="help component-about" data-testid={`about-${q.name}`}>{q.about}</p>{/if}
              <div class="seg">
                {#each q.choices as choice (choice)}
                  <div class="seg-opt">
                    <input
                      type="radio"
                      id={`${q.name}-${choice}`}
                      name={q.name}
                      value={choice}
                      bind:group={answers[q.name].choice}
                      required={!['store', 'mail'].includes(q.name) && !q.desktop}
                    />
                    <label for={`${q.name}-${choice}`}
                      >{q.labels?.[choice] ??
                        CHOICE_LABELS[choice]}{#if choice === 'need' && q.recommended !== false}<span
                          class="chip live rec">Recommended</span
                        >{/if}</label
                    >
                  </div>
                {/each}
              </div>
              <div class="component-more">
                {#if answers[q.name].choice === 'skip' && q.skip_consequence}
                  <div class="banner">
                    <Icon name="warning" size={20} />
                    <p class="note">{q.skip_consequence}</p>
                  </div>
                {/if}
                {#if q.name === 'database' && answers.database.choice === 'have'}
                  <fieldset class="sub">
                    <legend class="label">How should the hub's database be made?</legend>
                    <div class="options">
                      <div class="option">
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
                      <div class="option">
                        <input
                          type="radio"
                          id="db-manual"
                          name="db-method"
                          value="manual"
                          bind:group={answers.database.method}
                        />
                        <label for="db-manual">I will create the database myself</label>
                      </div>
                    </div>
                  </fieldset>
                {/if}
                {#if q.name === 'openprinthq' && answers.openprinthq.choice === 'need'}
                  <p class="help sub" data-testid="ophq-default">{ophqHelp}</p>
                {/if}
                {#if q.name === 'openprinthq' && answers.openprinthq.choice === 'have'}
                  <p class="help sub">
                    Connect the hub to it in the hub's settings once the hub is installed: Connections,
                    OpenPrintHQ Farm.
                  </p>
                {/if}
                {#if q.name === 'store' && answers.store.choice === 'need'}
                  <!-- The store the installer runs: its own public name and the shop's first settings (V2-STORE-02). -->
                  <div class="store-fields sub" data-testid="store-fields">
                    <p class="help">
                      Your shop gets a name of its own, the address customers open. It needs the reverse proxy
                      the installer runs.
                    </p>
                    <div class="field">
                      <label for="store-name">The store's name</label>
                      <input
                        id="store-name"
                        bind:value={answers.store.hostname}
                        placeholder="shop.example.com"
                        autocomplete="off"
                      />
                    </div>
                    <div class="field">
                      <label for="store-title">Shop title</label>
                      <input
                        id="store-title"
                        bind:value={answers.store.store_title}
                        placeholder="Workshop prints"
                      />
                    </div>
                    <div class="field">
                      <label for="store-email">Shop email, for orders and the administrator</label>
                      <input id="store-email" type="email" bind:value={answers.store.store_email} />
                    </div>
                    <div class="field-row">
                      <div class="field">
                        <label for="store-country">Country (and state)</label>
                        <input
                          id="store-country"
                          bind:value={answers.store.store_country}
                          placeholder="US:IA"
                        />
                      </div>
                      <div class="field">
                        <label for="store-currency">Currency</label>
                        <input
                          id="store-currency"
                          bind:value={answers.store.store_currency}
                          placeholder="USD"
                        />
                      </div>
                      <div class="field">
                        <label for="store-weight">Weight unit</label>
                        <select id="store-weight" bind:value={answers.store.store_weight_unit}>
                          <option value="lbs">lbs</option>
                          <option value="oz">oz</option>
                          <option value="kg">kg</option>
                          <option value="g">g</option>
                        </select>
                      </div>
                      <div class="field">
                        <label for="store-dimension">Size unit</label>
                        <select id="store-dimension" bind:value={answers.store.store_dimension_unit}>
                          <option value="in">in</option>
                          <option value="cm">cm</option>
                          <option value="mm">mm</option>
                          <option value="m">m</option>
                          <option value="yd">yd</option>
                        </select>
                      </div>
                    </div>
                    <label class="check">
                      <input type="checkbox" bind:checked={answers.store.store_taxes} />
                      Charge sales tax (set the rates in WooCommerce afterwards)
                    </label>
                    <label class="check">
                      <input type="checkbox" bind:checked={answers.store.store_public} />
                      Customers reach the store from the internet (a public certificate; its name needs a DNS record)
                    </label>
                    {#if answers.store.store_public !== false}
                      <!-- How customers reach a public store (V2-CF-06): a tunnel needs no open port. -->
                      <fieldset class="sub" data-testid="store-reach">
                        <legend class="body-2">How customers reach it</legend>
                        <label class="check">
                          <input
                            type="radio"
                            name="store-reach"
                            checked={answers.store.store_tunnel !== false}
                            onchange={() => (answers.store.store_tunnel = true)}
                          />
                          Through a Cloudflare Tunnel: no port to open on your router, and it works even when your
                          internet provider blocks incoming connections (CGNAT, blocked ports 80 and 443, or no
                          public address) (recommended)
                        </label>
                        <label class="check">
                          <input
                            type="radio"
                            name="store-reach"
                            checked={answers.store.store_tunnel === false}
                            onchange={() => (answers.store.store_tunnel = false)}
                          />
                          Directly: your router forwards ports 80 and 443 to this machine, which needs a public
                          address your internet provider does not block
                        </label>
                      </fieldset>
                    {/if}
                  </div>
                {/if}
                {#if q.desktop && answers[q.name].choice === 'need'}
                  <!-- One desktop for everyone or one each (V2-ORCA-09), for every desktop app. -->
                  <fieldset
                    class="sub"
                    data-testid={q.name === 'orcaslicer'
                      ? 'orca-desktops-choice'
                      : `${q.name}-desktops-choice`}
                  >
                    <legend class="body-2">Who uses each desktop</legend>
                    {#if st.orcaslicer_desktops?.per_person_allowed}
                      <label class="check">
                        <input
                          type="radio"
                          name={`${q.name}-desktops`}
                          value="per-person"
                          bind:group={answers[q.name].orcaslicer_desktops}
                          onchange={() => (deskPicked[q.name] = true)}
                        />
                        A desktop for each person: their own settings and files, and the printers the owner allows
                        them (recommended; about 1.5 GB of memory for each one open)
                      </label>
                    {/if}
                    <label class="check">
                      <input
                        type="radio"
                        name={`${q.name}-desktops`}
                        value="shared"
                        bind:group={answers[q.name].orcaslicer_desktops}
                        onchange={() => (deskPicked[q.name] = true)}
                      />
                      One desktop everyone shares: the same screen, settings and printers for all (about 1.5 GB
                      of memory)
                    </label>
                    {#if !st.orcaslicer_desktops?.per_person_allowed && st.orcaslicer_desktops?.refused?.message}
                      <p class="help">{st.orcaslicer_desktops.refused.message}</p>
                    {/if}
                  </fieldset>
                {/if}
                {#if q.name === 'store' && answers.store.choice === 'have'}
                  <p class="help sub">
                    Connect your WooCommerce with a REST key in the next step. The installer adds the hub's
                    order webhook to it.
                  </p>
                {/if}
                {#if q.name === 'proxy' && answers.proxy.choice === 'have'}
                  <div class="field sub">
                    <label for="hub-port">Port on this machine your proxy reaches the hub at (optional)</label
                    >
                    <input
                      id="hub-port"
                      inputmode="numeric"
                      bind:value={answers.proxy.hub_port}
                      placeholder="8080"
                    />
                  </div>
                  {#if answers.openprinthq?.choice === 'need'}
                    <div class="field sub">
                      <label for="ophq-port"
                        >Port on this machine your proxy reaches OpenPrintHQ Farm at (optional)</label
                      >
                      <input
                        id="ophq-port"
                        inputmode="numeric"
                        bind:value={answers.proxy.ophq_port}
                        placeholder="8088"
                      />
                    </div>
                  {/if}
                {/if}
              </div>
            </fieldset>
          {/if}
        {/each}
        {#if anyDesktop && filesPick}
          <!-- What may move between people's computers and the desktops (V2-APPS-09). -->
          <fieldset class="component" data-testid="desktop-files">
            <legend class="component-title">Files between people's computers and the desktops</legend>
            <p class="help component-about">
              Each desktop's file panel, or a file dropped onto it, moves files between the computer someone
              is using and the desktop's Files folder, where File, Open finds them. You can change this later
              here or in the hub's Settings.
            </p>
            <div class="stack-sm">
              {#each FILES_CHOICES as [id, label, about] (id)}
                <label class="check">
                  <input type="radio" name="desktop-files" value={id} bind:group={filesPick} />
                  <span><b>{label}</b>: {about}</span>
                </label>
              {/each}
            </div>
          </fieldset>
        {/if}
      </form>
    {:else if showAccounts}
      <ul class="plain accounts" aria-label="Accounts to create" data-testid="accounts">
        {#each st.accounts.needed as account (account.id)}
          <li class="panel" data-account={account.id}>
            <div class="row-line">
              <h3 class="panel-title">{account.name}</h3>
              <span class="chip {account.required ? 'warn' : ''}"
                >{account.required ? 'Needed' : 'Optional'}</span
              >
            </div>
            <p class="body-2">{account.why}</p>
            <ol class="todo">
              {#each account.todo as line, i (i)}<li>{line}</li>{/each}
            </ol>
            {#if account.link}
              <a href={account.link} target="_blank" rel="noopener noreferrer">Open {account.name}</a>
            {/if}
          </li>
        {/each}
      </ul>
    {:else if st.stage === 'steps'}
      {#each beforeApply as step (step.id)}
        <StepCard {step} onverify={verify} ondefer={defer} {busy} />
      {/each}
      {#if st.steps.some((/** @type {any} */ s) => s.after_apply)}
        <div class="panel">
          <p class="body-2">Once installed, the summary will ask you to check:</p>
          <ul class="plain">
            {#each st.steps.filter((/** @type {any} */ s) => s.after_apply) as s (s.id)}<li>
                {s.title}
              </li>{/each}
          </ul>
        </div>
      {/if}
      <!-- Focusable, so a keyboard reaches the review and scrolls it into view before Install, even when
           nothing else on this screen takes focus. -->
      <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
      <section class="panel" aria-labelledby="review-title" data-testid="review" tabindex="0">
        <h3 class="panel-title" id="review-title">What will be installed</h3>
        <dl class="facts">
          <div>
            <dt>Print farm</dt>
            <dd data-review="farm">
              OpenPrintHQ Farm, for {st.access.shop_name}.
              {st.components.answers.openprinthq?.choice === 'need'
                ? 'Installed for you, and the hub connected to it.'
                : 'The hub connects to the farm you run.'}
            </dd>
          </div>
          <div>
            <dt>Where the hub is used</dt>
            <dd data-review="access">
              {st.access.away_from_home
                ? 'Away from home too, over the internet'
                : 'Only at home or in the workshop'}
            </dd>
          </div>
          <div>
            <dt>The hub's name</dt>
            <dd data-review="hub-name">{st.access.hub_hostname}</dd>
          </div>
          {#if st.access.auth_url}
            <div>
              <dt>Signing in</dt>
              <dd data-review="auth-url">{st.access.auth_url}</dd>
            </div>
          {/if}
          {#if st.access.models_url}
            <div>
              <dt>The model library</dt>
              <dd data-review="models-url">{st.access.models_url}</dd>
            </div>
          {/if}
          {#if st.access.farm_url && st.components.answers.openprinthq?.choice === 'need'}
            <div>
              <dt>OpenPrintHQ Farm</dt>
              <dd data-review="farm-url">{st.access.farm_url}</dd>
            </div>
          {/if}
          {#if st.access.orcaslicer_url && st.components.answers.orcaslicer?.choice === 'need'}
            <div>
              <dt>OrcaSlicer in your browser</dt>
              <dd data-review="orcaslicer-url">{st.access.orcaslicer_url}</dd>
            </div>
          {/if}
          {#if st.access.laser_url}
            <div>
              <dt>Laser Crafting</dt>
              <dd data-review="laser-url">{st.access.laser_url}</dd>
            </div>
          {/if}
          {#if st.components.answers.store?.choice === 'need' && st.components.answers.store.hostname}
            <div>
              <dt>The store</dt>
              <dd data-review="store-url">https://{st.components.answers.store.hostname}</dd>
            </div>
          {/if}
          <div>
            <dt>The hub</dt>
            <dd data-review="hub">Installed for you</dd>
          </div>
          {#if st.components.crafts}
            <div>
              <dt>Crafts</dt>
              <dd data-review="crafts">
                {[
                  '3D Printing',
                  ...st.components.crafts
                    .filter((/** @type {any} */ c) => c.chosen)
                    .map((/** @type {any} */ c) => c.title),
                ].join(', ')}
              </dd>
            </div>
          {/if}
          {#each st.components.questions as q (q.name)}
            <div>
              <dt>{q.title}</dt>
              <dd data-review={q.name}>
                {(st.components.answers[q.name]?.choice &&
                  q.labels?.[st.components.answers[q.name].choice]) ||
                  (REVIEW_CHOICES[st.components.answers[q.name]?.choice] ?? 'Not answered')}
              </dd>
            </div>
          {/each}
        </dl>
        <p class="body-2">
          The installer downloads each part it installs, pinned to the exact version it was tested with, and
          runs it on this machine. Parts you already run are connected, not changed.
        </p>
      </section>
    {:else if st.stage === 'apply'}
      {#if finished}
        <section class="panel stack-sm" role="status" aria-labelledby="finished-title" data-testid="finished">
          <h3 class="panel-title" id="finished-title">OpenPrintHQ is installed</h3>
          <p>
            Open <a href={`https://${st.access.hub_hostname}`}>https://{st.access.hub_hostname}</a> and sign
            in with the login you chose. From now on the installation's settings are at
            <a href={`https://${st.access.hub_hostname}/manage/`}>https://{st.access.hub_hostname}/manage</a>.
          </p>
          {#if !st.access.away_from_home}
            <p class="body-2">
              Used only at home, each device must first find this name and trust the hub's certificate. Run
              this on the machine you installed on and open the link it prints. The page shows how, under
              Names and certificates, for 30 minutes.
            </p>
            <pre class="command"><code
                >sudo docker exec artisanhub-manager /app/artisanhub-manager signin-link --direct</code
              ></pre>
          {/if}
        </section>
      {:else if st.apply}
        <div class="panel">
          <div class={['bar', { attention: st.apply.state === 'failed' }]} aria-hidden="true">
            <span style:width={`${(100 * overall) / Math.max(st.apply.phases.length, 1)}%`}></span>
          </div>
          <ol class="rows phases" aria-label="Installation phases" aria-live="polite">
            {#each st.apply.phases as phase (phase.id)}
              {const fraction = $derived(phaseFraction(phase))}
              <li data-phase={phase.id} data-status={phase.status}>
                <div class="row-line">
                  <span class="row-title">{phase.title}</span>
                  <span class="chip {tone(phase.status)}"
                    >{#if phase.status === 'done'}<Icon name="check" size={12} />{/if}{phase.status}</span
                  >
                </div>
                <!-- Each phase's own progress (B10): how far a download or a wait is, filled once done. -->
                <div
                  class={[
                    'bar phase-bar',
                    {
                      attention: phase.status === 'failed',
                      busy: phase.status === 'running' && fraction === null,
                    },
                  ]}
                  role="progressbar"
                  aria-label={phase.title}
                  aria-valuemin="0"
                  aria-valuemax="100"
                  aria-valuenow={fraction === null ? undefined : Math.round(100 * fraction)}
                  data-testid="phase-progress"
                >
                  <span style:width={fraction === null ? undefined : `${100 * fraction}%`}></span>
                </div>
                {#if phase.status === 'running' && phase.progress?.detail}
                  <p class="phase-detail muted" data-testid="phase-detail">{phaseDetail(phase)}</p>
                {/if}
                {#if phase.error}<ErrorBox error={phase.error} />{/if}
              </li>
            {/each}
          </ol>
        </div>
        {#if st.apply.state === 'failed' && st.name_open}
          <!-- A name with a typo would otherwise lock the owner out: Try again only repeats it. -->
          <HubName
            name={st.access.hub_hostname}
            away={!!st.access.away_from_home}
            first={!st.installed}
            {busy}
            {act}
            {call}
          />
        {/if}
      {:else}
        <p class="body-2">Starting...</p>
      {/if}
    {:else if st.stage === 'summary' && section === 'names'}
      <HubName name={st.access.hub_hostname} away={!!st.access.away_from_home} {busy} {call} />
      {#if st.access.away_from_home === false && servedNames.length}
        <section class="panel" aria-labelledby="names-title" data-testid="names-panel">
          <h3 class="panel-title" id="names-title">Make the names reach this machine</h3>
          <p class="body-2">
            This hub is used only at home, so no public DNS knows its names. Each device that opens it must
            find these names at {proxyHere ? 'this machine' : 'the machine that runs your reverse proxy'}, or
            the browser says the server is not found.
          </p>
          <ul class="rows names" aria-label="Names this installation serves">
            {#each servedNames as name (name)}
              <li><code>{name}</code><span class="body-2">points to</span><code>{address}</code></li>
            {/each}
          </ul>
          <p class="body-2" data-testid="address-note">
            {#if !proxyHere}
              Use the address of the machine that runs your reverse proxy in place of ADDRESS.
            {:else if address !== 'ADDRESS'}
              {address} is this machine's address: it is the one you opened this page at.
            {:else if loopback}
              You opened this page on this machine itself. Use its address on your network in place of
              ADDRESS.
            {:else}
              You opened this page as {pageHost}. Use this machine's address in place of ADDRESS, the address
              {pageHost} has on your network.
            {/if}
          </p>
          <div class="ways">
            <div class="way">
              <h4 class="way-title">On your router, for every device</h4>
              <p class="body-2">
                In your router's settings, add a local DNS entry for each name above, pointing to {address}.
                Routers call it a static DNS entry, a local hostname or a host override.
              </p>
            </div>
            <div class="way">
              <h4 class="way-title">Or in each device's hosts file</h4>
              <p class="body-2">
                Add these lines to C:\Windows\System32\drivers\etc\hosts on Windows, or /etc/hosts on macOS
                and Linux. iPhone, iPad and Android have no hosts file you can edit: use the router.
              </p>
              <pre data-testid="hosts-lines">{hostsLines}</pre>
              <div class="actions">
                <button type="button" class="secondary sm" onclick={() => copy(hostsLines)}
                  ><Icon name="copy" size={14} />Copy the lines</button
                >
                <span class="help" aria-live="polite">{copied ? 'Copied.' : ''}</span>
              </div>
            </div>
          </div>
        </section>
      {/if}
      {#if st.tls?.mode === 'lan'}
        <section class="panel" aria-labelledby="trust-title">
          <h3 class="panel-title" id="trust-title">Trust this installation on your devices</h3>
          <p class="body-2">
            The hub uses a certificate from this installation's own authority, limited to its own names.
            Install it on each device once: <a href={`${base}/api/v1/install/ca.crt`} download
              >Download the certificate</a
            >.
          </p>
          {#each Object.entries(st.tls.trust_instructions) as [os, text] (os)}
            <details>
              <summary>{OS_LABELS[os] ?? os}</summary>
              <p class="body-2">{text}</p>
            </details>
          {/each}
        </section>
      {/if}
    {:else if st.stage === 'summary' && section === 'overview'}
      {#if st.manage_url}
        <!-- B45: from now on this installation is run from the hub, signed in as one of its admins. -->
        <div class="panel hint" data-testid="manage-url">
          <Icon name="check" size={20} />
          <p class="body-2">
            From now on, run this installation from <a href={st.manage_url}>{st.manage_url}</a>, signed in to
            the hub as one of its admins. This page's own address stops answering other computers.
          </p>
        </div>
      {/if}
      <section class="stack-sm" aria-labelledby="pending-title">
        <div class="section-head">
          <h3 class="panel-title" id="pending-title">Still to do</h3>
          {#if later.length}
            <p class="chip warn" data-testid="pending-count">
              {plural(later.length, 'step', 'steps')} left. Each can be done now or later.
            </p>
          {:else}
            <p class="chip ok" data-testid="pending-count">Nothing. Everything is checked.</p>
          {/if}
        </div>
        {#each later as step (step.id)}
          <StepCard {step} onverify={verify} {busy} />
        {/each}
        {#if passedLater.length}
          <details class="panel">
            <summary>Done</summary>
            <ul class="plain">
              {#each passedLater as s (s.id)}<li>{s.title}</li>{/each}
            </ul>
          </details>
        {/if}
      </section>
      {#if st.update?.ready}
        {@render updateReady()}
      {/if}
    {:else if st.stage === 'summary' && section === 'printers'}
      {#if st.printer_sites?.length}
        <!-- B33: printers on another network join through OpenPrintHQ Link; optional. -->
        <section class="stack-sm" aria-labelledby="printer-sites-title" data-testid="printer-sites">
          <div class="section-head">
            <h3 class="panel-title" id="printer-sites-title">Printers on another network</h3>
            <p class="body-2">Optional. Only for printers this machine cannot reach on its own network.</p>
          </div>
          {#each st.printer_sites as step (step.id)}
            <StepCard {step} onverify={verify} {busy} />
          {/each}
        </section>
      {/if}
      {#if st.printers_page}
        <!-- B41: printers are added here, during the install and any time after. -->
        <Printers {busy} {call} />
      {/if}
    {:else if st.stage === 'summary' && section === 'companions'}
      {#if st.companions?.length}
        <!-- The hub's companions, each with its key shown once (V2-ADD-01, V2-ADD-02). -->
        <section class="stack-sm" aria-labelledby="companions-title" data-testid="companions">
          <div class="section-head">
            <h3 class="panel-title" id="companions-title">Connect the hub's companions</h3>
            <p class="body-2">Optional. Each passes on its own once the companion has used its key.</p>
          </div>
          {#each st.companions as step (step.id)}
            <StepCard {step} onverify={verify} {busy} />
          {/each}
        </section>
      {/if}
    {:else if st.stage === 'summary' && section === 'apps'}
      {#if st.apps?.length}
        <Apps
          apps={st.apps}
          parking={st.parking}
          signins={st.signins}
          desktopFiles={st.desktop_files}
          perPersonAllowed={!!st.orcaslicer_desktops?.per_person_allowed}
          {busy}
          {act}
          {call}
        />
      {/if}
      {#if st.components.crafts}
        <Crafts crafts={st.components.crafts} {busy} {act} {call} />
      {/if}
      {#if st.orcaslicer_desktops?.current}
        <OrcaDesktops desktops={st.orcaslicer_desktops} {busy} {act} {call} />
        {#if st.orcaslicer_desktops.current === 'per-person'}
          <OrcaShares {busy} {call} />
        {/if}
      {/if}
      {#if st.orcaslicer_update}
        <OrcaSlicerUpdate update={st.orcaslicer_update} {busy} {act} {call} />
      {/if}
    {:else if st.stage === 'summary' && section === 'store'}
      {#if st.store_updates}
        <StoreUpdates updates={st.store_updates} {busy} {act} {call} />
      {/if}
    {:else if st.stage === 'summary' && section === 'machine'}
      <Machine {busy} {call} />
    {:else if st.stage === 'summary' && section === 'backups'}
      {#if st.backup}
        <Backups backup={st.backup} standby={st.standby} {busy} {act} {call} />
      {/if}
      <p class="body-2">
        To put this installation back as it was in a backup, or to move it to another machine,
        <a href={`${base}/restore`}>restore from a backup</a>.
      </p>
    {/if}
  </div>

  {#if st.stage !== 'summary' && !(st.stage === 'apply' && st.apply?.state !== 'failed')}
    <div class="foot">
      <div class="actions">
        {#if stageIndex > 0 && canGoBack}
          <button type="button" class="ghost" disabled={busy} onclick={() => back(st.stages[stageIndex - 1])}
            ><Icon name="back" size={16} />Back</button
          >
        {/if}
      </div>
      <div class="actions">
        {#if st.stage === 'preflight'}
          <button
            type="submit"
            form="preflight-form"
            class={st.preflight.checks.length ? 'secondary' : ''}
            disabled={busy}>Run the checks</button
          >
          {#if st.preflight.checks.length}
            <button type="button" disabled={busy} onclick={() => act(() => post('/preflight/continue'))}
              >Continue</button
            >
          {/if}
        {:else if st.stage === 'access' && mode === 'express'}
          <button type="submit" form="express-form" disabled={busy}
            >{busy ? 'Installing...' : 'Install everything'}</button
          >
        {:else if st.stage === 'access'}
          <button type="submit" form="access-form" disabled={busy}>Continue</button>
        {:else if st.stage === 'components'}
          <button type="submit" form="components-form" disabled={busy}>Continue</button>
        {:else if showAccounts}
          <button type="button" disabled={busy} onclick={() => act(() => post('/accounts/seen'))}
            >I have them, continue</button
          >
        {:else if st.stage === 'steps'}
          {#if st.pending.blocking.length}
            <p class="chip warn" data-testid="blocking">
              Still to do before installing: {plural(st.pending.blocking.length, 'step', 'steps')}.
            </p>
          {/if}
          <button
            type="button"
            disabled={busy || st.pending.blocking.length > 0}
            onclick={() => act(() => post('/apply'))}>Install</button
          >
        {:else if st.stage === 'apply'}
          <button type="button" disabled={busy} onclick={() => act(() => post('/apply'))}>Try again</button>
        {/if}
      </div>
    </div>
  {/if}
{:else if error}
  <div class="body scroll"><ErrorBox {error} /></div>
{:else}
  <p class="body-2">Loading...</p>
{/if}

<style>
  .head {
    display: flex;
    flex-direction: column;
    gap: 6px;
    flex: none;
  }
  .head h2:focus {
    box-shadow: none;
    outline: none;
  }
  .body {
    flex: 1 1 auto;
    display: flex;
    flex-direction: column;
    gap: 16px;
    /* Room for focus rings at the scroll edges. */
    margin: -4px;
    padding: 4px;
  }
  .foot {
    flex: none;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 12px;
    padding-top: 2px;
  }
  .foot .chip {
    white-space: normal;
  }
  .stack {
    display: flex;
    flex-direction: column;
    gap: 16px;
  }
  .stack-sm {
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  legend.panel-title {
    margin-bottom: 10px;
  }
  ul.accounts {
    list-style: none;
    padding-left: 0;
    gap: 12px;
  }
  .accounts .panel {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  ol.todo {
    margin: 0;
    padding-left: 1.4em;
    display: flex;
    flex-direction: column;
    gap: 4px;
    font-size: 14px;
    color: var(--text-2);
  }
  .row-line {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  .row-title {
    font-size: 14px;
  }
  .row-text {
    display: flex;
    flex-direction: column;
    gap: 2px;
    min-width: 0;
  }
  .row-detail {
    font-size: 12px;
    color: var(--text-2);
  }
  .hint {
    flex-direction: row;
    align-items: flex-start;
    gap: 12px;
  }
  .hint p {
    max-width: 900px;
  }
  .hint > :global(svg) {
    flex: none;
    color: var(--accent);
    margin-top: 1px;
  }
  .facts {
    margin: 0;
    display: flex;
    flex-direction: column;
  }
  .facts > div {
    display: grid;
    grid-template-columns: minmax(180px, 320px) 1fr;
    gap: 4px 16px;
    padding: 8px 0;
    border-top: 1px solid var(--row-line);
  }
  .facts > div:first-child {
    border-top: 0;
  }
  .facts dt {
    font-size: 13px;
    color: var(--text-2);
  }
  .facts dd {
    margin: 0;
    font-size: 14px;
  }
  .names {
    gap: 0;
  }
  .names > li {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px 10px;
    padding: 6px 0;
  }
  .ways {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
    gap: 16px;
  }
  .way {
    display: flex;
    flex-direction: column;
    gap: 8px;
    min-width: 0;
  }
  .way-title {
    font-size: 14px;
    font-weight: 600;
  }
  .rec {
    margin-left: 8px;
    padding: 0 7px;
    font-size: 11px;
    font-weight: 500;
  }
  .seg-opt input:checked + label .rec {
    background: rgba(29, 42, 52, 0.08);
    border-color: var(--on-accent);
    color: var(--on-accent);
  }
  .checks {
    padding: 4px 18px;
    gap: 0;
  }
  .phases {
    padding: 0;
  }
  .store-fields {
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .field-row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
    gap: 10px;
  }
  .check {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .phase-bar {
    height: 4px;
    margin-top: 8px;
  }
  .phase-bar.busy > span {
    width: 30%;
    animation: phase-busy 1.4s ease-in-out infinite;
  }
  @keyframes phase-busy {
    from {
      transform: translateX(-100%);
    }
    to {
      transform: translateX(340%);
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .phase-bar.busy > span {
      animation: none;
      width: 100%;
      opacity: 0.35;
    }
  }
  .phase-detail {
    margin: 6px 0 0;
    font-size: 13px;
  }
  details.panel {
    display: block;
  }
  details.panel[open] > summary {
    margin-bottom: 8px;
  }
  .components {
    padding-top: 4px;
    padding-bottom: 4px;
    gap: 0;
  }
  /* The legend is the visible title, floated so the choices can sit beside it on the same line; a floated
     legend still names its fieldset. */
  .component {
    display: flow-root;
    padding: 14px 0;
    border-top: 1px solid var(--row-line);
  }
  .component:first-of-type {
    border-top: 0;
  }
  legend.component-title {
    float: left;
    /* Long titles wrap beside the choices rather than pushing them to a line of their own. */
    max-width: 45%;
    margin: 0 16px 0 0;
    padding: 9px 0;
    font-size: 16px;
    font-weight: 600;
    line-height: 1.4;
  }
  .component > .seg {
    float: right;
  }
  .component-more {
    clear: both;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .component-more:has(> *) {
    padding-top: 10px;
  }
  .sub {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .sub legend {
    margin-bottom: 8px;
  }
  .section-head {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px 14px;
  }
  .section-head .chip {
    white-space: normal;
  }
  .stages {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .stage {
    box-sizing: border-box;
    width: 100%;
    display: flex;
    align-items: center;
    justify-content: flex-start;
    gap: 12px;
    height: auto;
    padding: 9px 12px;
    border-radius: 12px;
    font-size: 14px;
    font-weight: 400;
    text-align: left;
    white-space: normal;
    background: transparent;
    border: 0;
    color: var(--text-upcoming);
  }
  button.stage:hover:not(:disabled) {
    filter: none;
    background: rgba(255, 255, 255, 0.08);
  }
  button.stage:disabled {
    opacity: 1;
    cursor: progress;
  }
  .badge {
    flex: none;
    width: 26px;
    height: 26px;
    border-radius: 13px;
    display: grid;
    place-items: center;
    font-size: 12px;
    font-weight: 600;
    box-sizing: border-box;
    border: 1px solid rgba(255, 255, 255, 0.3);
  }
  li.done .stage {
    color: var(--text);
  }
  li.done .badge,
  li.current .badge {
    background: var(--accent);
    color: var(--on-accent);
    border-color: var(--accent);
  }
  .stage .count {
    margin-left: auto;
  }
  li.current .stage {
    background: rgba(255, 255, 255, 0.88);
    color: var(--on-accent);
    font-weight: 600;
  }
</style>
