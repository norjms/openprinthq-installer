<script>
  // The installer's first step (B9): its license agreement and the open-source software it can set up, each
  // under its own license. Nothing else in the installer works until someone accepts the text in force; a new
  // text is asked again (B14), and each acceptance is sent to us with the installation's fingerprint (B16).
  // The text scrolls; the accept bar stays in view at the bottom of the card (B17).
  import { onMount } from 'svelte';
  import { ApiError, acceptLicense } from './api.js';
  import ErrorBox from './ErrorBox.svelte';
  import Icon from './Icon.svelte';

  /** @type {{ license: any, onaccepted: (license: any) => void }} */
  let { license, onaccepted } = $props();

  let agreed = $state(false);
  let busy = $state(false);
  /** @type {any} */
  let error = $state(null);
  /** @type {HTMLElement | undefined} */
  let heading = $state();

  onMount(() => heading?.focus());

  /**
   * The agreement's plain Markdown as blocks to render as text: headings, paragraphs and lists. Nothing in it
   * is ever inserted as HTML. `**bold**` becomes parts to emphasise.
   * @param {string} text
   */
  function blocks(text) {
    /** @type {{ kind: string, parts?: { strong: boolean, text: string }[], items?: { strong: boolean, text: string }[][] }[]} */
    const out = [];
    const inline = (/** @type {string} */ s) =>
      s
        .split(/(\*\*[^*]+\*\*)/)
        .filter(Boolean)
        .map((p) =>
          p.startsWith('**') && p.endsWith('**')
            ? { strong: true, text: p.slice(2, -2) }
            : { strong: false, text: p },
        );
    for (const chunk of text.split(/\n\s*\n/)) {
      const lines = chunk
        .split('\n')
        .map((l) => l.trim())
        .filter(Boolean);
      if (!lines.length) continue;
      if (lines[0].startsWith('# ')) continue; // the title is the screen's own heading
      if (lines[0].startsWith('## ')) {
        out.push({ kind: 'h', parts: inline(lines[0].slice(3)) });
        continue;
      }
      if (lines[0].startsWith('- ')) {
        /** @type {string[]} */
        const items = [];
        for (const line of lines) {
          if (line.startsWith('- ')) items.push(line.slice(2));
          else items[items.length - 1] += ` ${line}`;
        }
        out.push({ kind: 'ul', items: items.map(inline) });
        continue;
      }
      out.push({ kind: 'p', parts: inline(lines.join(' ')) });
    }
    return out;
  }

  const content = $derived(blocks(license.text));

  async function accept() {
    busy = true;
    try {
      onaccepted(await acceptLicense(license.version));
      error = null;
    } catch (e) {
      error = e instanceof ApiError ? e.error : { code: 'INTERNAL_ERROR', message: String(e) };
    } finally {
      busy = false;
    }
  }
</script>

{#snippet text(parts)}
  {#each parts as part, i (i)}{#if part.strong}<strong>{part.text}</strong>{:else}{part.text}{/if}{/each}
{/snippet}

<section class="license" data-testid="license-screen" aria-labelledby="license-title">
  <div class="head">
    <p class="eyebrow">{license.updated ? 'The terms have changed' : 'Before you start'}</p>
    <h2 class="title" id="license-title" tabindex="-1" bind:this={heading} data-testid="stage-heading">
      License agreement
    </h2>
    <p class="lede">
      {#if license.updated}
        The license agreement has a new version. It applies only once you accept it, and the installer goes no
        further until you do.
      {:else}
        Read the installer's license agreement and accept it to continue. The installer goes no further until
        you do.
      {/if}
    </p>
  </div>

  <!-- One scrolling region for the agreement and the software list, so the accept bar below always stays in
       view. A scrolling region has to take keyboard focus so it can be scrolled without a mouse (axe's
       scrollable-region-focusable), which svelte-check reads as a non-interactive element with a tabindex. -->
  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
  <div
    class="body scroll"
    role="region"
    aria-label="License agreement text"
    tabindex="0"
    data-testid="license-text"
  >
    <div class="panel">
      <h3 class="panel-title">{license.title}, version {license.version}</h3>
      <div class="agreement">
        {#each content as block, i (i)}
          {#if block.kind === 'h'}
            <h4>{@render text(block.parts ?? [])}</h4>
          {:else if block.kind === 'ul'}
            <ul>
              {#each block.items ?? [] as item, j (j)}<li>{@render text(item)}</li>{/each}
            </ul>
          {:else}
            <p>{@render text(block.parts ?? [])}</p>
          {/if}
        {/each}
      </div>
    </div>

    <div class="panel">
      <h3 class="panel-title" id="components-title">Open-source software the installer can set up</h3>
      <p class="muted">
        Each is licensed to you by its own authors under its own license, not under the agreement above, and
        is pulled from its publisher only when your installation needs it.
      </p>
      <table class="components" aria-labelledby="components-title" data-testid="license-components">
        <thead>
          <tr><th scope="col">Software</th><th scope="col">What it does</th><th scope="col">License</th></tr>
        </thead>
        <tbody>
          {#each license.components as c (c.name)}
            <tr>
              <th scope="row"><a href={c.url} target="_blank" rel="noopener noreferrer">{c.name}</a></th>
              <td>{c.what}</td>
              <td>{c.license}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  </div>

  {#if error}<ErrorBox {error} />{/if}

  <div class="accept" data-testid="license-accept-bar">
    <p class="notice" data-testid="license-notice">{license.notice}</p>
    <div class="accept-row">
      <label class="check">
        <input type="checkbox" bind:checked={agreed} data-testid="license-agree" />
        I have read the {license.title}, version {license.version}, and accept it
      </label>
      <button
        type="button"
        class="btn"
        disabled={!agreed || busy}
        onclick={accept}
        data-testid="license-accept"><Icon name="check" size={16} />Accept and continue</button
      >
    </div>
  </div>
</section>

<style>
  .license {
    display: flex;
    flex-direction: column;
    gap: 18px;
    flex: 1 1 auto;
    min-height: 0;
  }
  .head,
  .accept {
    flex: none;
  }
  .body {
    flex: 1 1 auto;
    min-height: 0;
    display: flex;
    flex-direction: column;
    gap: 18px;
    padding-right: 8px;
  }
  .agreement {
    line-height: 1.55;
  }
  .agreement h4 {
    margin: 16px 0 6px;
    font-size: 15px;
  }
  .agreement p,
  .agreement ul {
    margin: 0 0 10px;
  }
  .agreement ul {
    padding-left: 20px;
  }
  .components {
    width: 100%;
    border-collapse: collapse;
    font-size: 14px;
  }
  .components th,
  .components td {
    text-align: left;
    vertical-align: top;
    padding: 8px 10px 8px 0;
    border-top: 1px solid var(--row-line);
  }
  .components thead th {
    border-top: none;
    font-weight: 600;
  }
  .components tbody th {
    font-weight: 500;
    white-space: nowrap;
  }
  .accept {
    display: flex;
    flex-direction: column;
    gap: 10px;
    padding-top: 14px;
    border-top: 1px solid var(--row-line);
  }
  .notice {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    margin: 0;
    font-size: 13px;
    line-height: 1.45;
  }
  .accept-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  .check {
    display: flex;
    align-items: center;
    gap: 10px;
  }
  @media (max-width: 700px) {
    .components tbody th {
      white-space: normal;
    }
  }
</style>
