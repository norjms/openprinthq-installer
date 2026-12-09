<script>
  import { untrack } from 'svelte';
  // The desktop apps, on the summary (V2-APPS-04): each a slicer or design app in a browser tab. Changing them
  // applies the installation again, which starts the apps added and takes away those left out; their settings
  // and people's files stay.
  /**
   * @type {{
   *   apps: { id: string, title: string, craft: string, about: string, experimental: boolean,
   *           craft_on?: boolean, installed: boolean, desktops: string | null, url: string | null }[],
   *   parking?: { minutes: number, choices: number[], parked: string[] } | null,
   *   signins?: { shared: boolean } | null,
   *   desktopFiles?: string | null,
   *   perPersonAllowed: boolean,
   *   busy: boolean,
   *   act: (fn: () => Promise<any>) => Promise<void>,
   *   call: (method: string, path: string, body?: unknown) => Promise<any>,
   * }}
   */
  let {
    apps,
    parking = null,
    signins = null,
    desktopFiles = null,
    perPersonAllowed,
    busy,
    act,
    call,
  } = $props();
  // What may move between people's computers and the desktops (V2-APPS-09); the hub's Settings changes it too.
  let filesPick = $state(untrack(() => desktopFiles ?? 'both'));
  const FILES_LABELS = /** @type {Record<string, string>} */ ({
    both: 'Upload and download',
    download: 'Download only',
    upload: 'Upload only',
    off: 'Off',
  });
  const saveFiles = () =>
    act(async () => {
      await call('PUT', '/desktop-files', { files: filesPick });
      return call('GET', '/state');
    });
  // Whether the shared desktops share web sign-ins (OPHQ-163); a person's desktops always share their own.
  let shareSignins = $state(untrack(() => !!signins?.shared));
  const saveSignins = () =>
    act(async () => {
      await call('PUT', '/signins', { shared: shareSignins });
      return call('GET', '/state');
    });
  // When a desktop nobody has open is parked (V2-APPS-07): its app stopped where it is, its memory free.
  let parkMinutes = $state(untrack(() => parking?.minutes ?? 5));
  const parkLabel = (m) => (m === 0 ? 'Never' : m === 60 ? 'After 1 hour' : `After ${m} minutes`);
  const savePark = () =>
    act(async () => {
      await call('PUT', '/parking', { minutes: Number(parkMinutes) });
      return call('GET', '/state');
    });

  const CRAFTS = /** @type {Record<string, string>} */ ({
    '3d_printing': '3D Printing',
    laser: 'Laser Crafting',
    sublimation: 'Sublimation',
    graphic_art: 'Graphic Art',
  });
  /** @param {any[]} list */
  const chosen = (list) =>
    Object.fromEntries(list.filter((a) => a.installed).map((a) => [a.id, a.desktops ?? 'shared']));
  // What the owner picks, starting from what the installation has; the state after Apply matches it.
  /** @type {Record<string, boolean>} */
  let on = $state(untrack(() => Object.fromEntries(apps.map((a) => [a.id, a.installed]))));
  /** @type {Record<string, string>} */
  let who = $state(
    untrack(() =>
      Object.fromEntries(apps.map((a) => [a.id, a.desktops ?? (perPersonAllowed ? 'per-person' : 'shared')])),
    ),
  );
  const wanted = $derived(Object.fromEntries(apps.filter((a) => on[a.id]).map((a) => [a.id, who[a.id]])));
  const changed = $derived(JSON.stringify(wanted) !== JSON.stringify(chosen(apps)));
  const apply = () =>
    act(async () => {
      await call('POST', '/apps', { apps: wanted });
      return call('GET', '/state');
    });
</script>

<section class="panel stack-sm" aria-labelledby="apps-title" data-testid="apps-summary">
  <h3 class="panel-title" id="apps-title">Apps in the browser</h3>
  <p class="body-2">
    Each app runs as a desktop in a browser tab, at the hub's address, for the owners and the people given it
    on People. Each one open uses about 1.5 GB of memory.
  </p>
  {#each apps as a (a.id)}
    <div class="stack-xs" data-testid={`app-${a.id}`}>
      <label class="check">
        <input type="checkbox" bind:checked={on[a.id]} disabled={busy} />
        <span
          ><b>{a.title}</b> <span class="muted">({CRAFTS[a.craft] ?? a.craft})</span>{#if a.experimental}
            <span class="chip attention">Experimental</span>{/if}{#if a.about}: {a.about}{/if}</span
        >
      </label>
      {#if on[a.id] && a.craft_on === false}
        <p class="body-2 muted sub" data-testid={`app-${a.id}-craft`}>
          The hub lists it under {CRAFTS[a.craft] ?? a.craft}: turn that craft on to see it there.
        </p>
      {/if}
      {#if on[a.id]}
        <fieldset class="sub">
          <legend class="body-2">Who uses each desktop</legend>
          {#if perPersonAllowed}
            <label class="check"
              ><input
                type="radio"
                name={`${a.id}-who`}
                value="per-person"
                bind:group={who[a.id]}
                disabled={busy}
              />
              A desktop for each person</label
            >
          {/if}
          <label class="check"
            ><input type="radio" name={`${a.id}-who`} value="shared" bind:group={who[a.id]} disabled={busy} />
            One desktop everyone shares</label
          >
        </fieldset>
      {/if}
      {#if a.installed && a.url}
        <p class="body-2 sub">Open it at <a href={a.url}>{a.url}</a></p>
      {/if}
    </div>
  {/each}
  <div class="actions">
    <button type="button" class="secondary sm" disabled={busy || !changed} onclick={apply}
      >Apply these apps</button
    >
  </div>
  <p class="body-2">An app taken away keeps its settings and people's files, ready if it is added again.</p>
  {#if parking}
    <div class="stack-xs" data-testid="parking">
      <label class="body-2" for="park-minutes"><b>Park desktops nobody has open</b></label>
      <p class="body-2 muted">
        A parked desktop is paused exactly as it was, unsaved work included, and its memory is free for the
        rest of this machine. It wakes in a few seconds when someone opens it again.
      </p>
      <div class="actions">
        <select id="park-minutes" bind:value={parkMinutes} disabled={busy}>
          {#each parking.choices as m (m)}<option value={m}>{parkLabel(m)}</option>{/each}
        </select>
        <button
          type="button"
          class="secondary sm"
          disabled={busy || Number(parkMinutes) === parking.minutes}
          onclick={savePark}>Save</button
        >
      </div>
    </div>
  {/if}
  {#if desktopFiles}
    <div class="stack-xs" data-testid="desktop-files">
      <label class="body-2" for="desktop-files"
        ><b>Files between people's computers and the desktops</b></label
      >
      <p class="body-2 muted">
        What each desktop's file panel may do. Uploads land in the desktop's Files folder, where File, Open
        finds them. The hub's owner can change this in the hub's Settings too; the two stay the same.
      </p>
      <p class="body-2 muted" data-testid="desktop-files-timing">
        A change takes a few minutes to apply. The shared desktops restart with it, so anyone working in one
        should save first; each person's own desktop takes it the next time it starts. A change made in the
        hub's Settings reaches the desktops the same way, within a few minutes.
      </p>
      <div class="actions">
        <select id="desktop-files" bind:value={filesPick} disabled={busy}>
          {#each Object.entries(FILES_LABELS) as [id, label] (id)}<option value={id}>{label}</option>{/each}
        </select>
        <button
          type="button"
          class="secondary sm"
          disabled={busy || filesPick === desktopFiles}
          onclick={saveFiles}>Apply</button
        >
      </div>
    </div>
  {/if}
  {#if signins}
    <div class="stack-xs" data-testid="signins">
      <label class="check"
        ><input type="checkbox" bind:checked={shareSignins} disabled={busy} />
        <b>Shared desktops share web sign-ins</b></label
      >
      <p class="body-2 muted">
        Sign in to a site in one shared desktop's Firefox and every shared desktop is signed in. Everyone
        given any shared desktop can then use those sign-ins. With a desktop for each person, each person's
        desktops always share their own sign-ins and nobody else's.
      </p>
      <div class="actions">
        <button
          type="button"
          class="secondary sm"
          disabled={busy || shareSignins === signins.shared}
          onclick={saveSignins}>Apply</button
        >
      </div>
    </div>
  {/if}
</section>
