<script>
  import { untrack } from 'svelte';
  // What the hub is for, on the summary (V2-CRAFT-04): 3D printing always, and the optional crafts. Changing
  // them applies the installation again, which installs or removes Laser Crafting's tools.
  /**
   * @type {{
   *   crafts: { name: string, title: string, about: string, chosen: boolean }[],
   *   busy: boolean,
   *   act: (fn: () => Promise<any>) => Promise<void>,
   *   call: (method: string, path: string, body?: unknown) => Promise<any>,
   * }}
   */
  let { crafts, busy, act, call } = $props();

  // What the owner ticks, starting from what the installation has; the state after Apply matches it.
  let picks = $state(untrack(() => crafts.filter((c) => c.chosen).map((c) => c.name)));
  const now = $derived(crafts.filter((c) => c.chosen).map((c) => c.name));
  const changed = $derived(picks.length !== now.length || picks.some((p) => !now.includes(p)));
  const apply = () =>
    act(async () => {
      await call('POST', '/crafts', { crafts: picks });
      return call('GET', '/state');
    });
</script>

<section class="panel stack-sm" aria-labelledby="crafts-title" data-testid="crafts-summary">
  <h3 class="panel-title" id="crafts-title">What your shop makes</h3>
  <p class="body-2">
    The hub shows tools for these crafts. 3D printing is always on; a craft you leave out never appears in the
    hub.
  </p>
  <label class="check"><input type="checkbox" checked disabled /> 3D Printing (always)</label>
  {#each crafts as c (c.name)}
    <label class="check">
      <input type="checkbox" name="summary-crafts" value={c.name} bind:group={picks} disabled={busy} />
      <span><b>{c.title}</b>: {c.about}</span>
    </label>
  {/each}
  <div class="actions">
    <button type="button" class="secondary sm" disabled={busy || !changed} onclick={apply}
      >Apply these crafts</button
    >
  </div>
  <p class="body-2">
    Applying installs or removes Laser Crafting's tools and restarts nothing else. A craft can also be hidden
    for everyone from the hub's Settings, Crafts.
  </p>
</section>
