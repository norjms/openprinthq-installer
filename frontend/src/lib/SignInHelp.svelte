<script>
  import { base } from '#lib/base.js';
  // What to do when this browser is not signed in to the installer (V1-MGR-06): open the newest sign-in link
  // from the manager's log, or make a new one on the host. A link that did not work says so first. The
  // command shown is the one for the build that is running (B5).
  import { onMount } from 'svelte';
  import ErrorBox from './ErrorBox.svelte';
  import { LOGS_COMMAND, linkCommand } from './session.svelte.js';

  /** @type {{ error?: { code: string, message: string, check?: string[], detail?: string } | null }} */
  let { error = null } = $props();

  /** @type {string | undefined} */
  let build = $state(undefined);
  const command = $derived(linkCommand(build));

  onMount(async () => {
    try {
      const response = await fetch(`${base}/health`);
      if (response.ok) build = (await response.json()).build;
    } catch {
      // Without an answer, the compiled image's command is shown: it is the one released.
    }
  });
</script>

<section class="signin" data-testid="signin-screen" aria-labelledby="signin-title">
  <div class="head">
    <p class="eyebrow">Sign in</p>
    <h2 class="title" id="signin-title" data-testid="signin-heading">Sign in to the installer</h2>
    <p class="lede">
      The installer can change everything on this machine, so it needs its own sign-in. There is no account to
      create: open the one-time sign-in link the manager wrote in its log, and this browser stays signed in
      for 30 days.
    </p>
  </div>

  {#if error}<div data-testid="signin-error"><ErrorBox {error} /></div>{/if}

  <div class="panel">
    <h3 class="panel-title">Find the link in the manager's log</h3>
    <p class="body-2">
      Each time the manager starts while no browser is signed in, it writes a new link, and only the newest
      one works. On the machine running the manager, this shows it:
    </p>
    <pre data-testid="signin-logs-command">{LOGS_COMMAND}</pre>
    <p class="body-2">
      Open the link it prints in this browser. If the link starts with http://&lt;this machine&gt;, the
      manager was started without its address: put this computer's address in its place, as in the address bar
      now.
    </p>
  </div>

  <div class="panel">
    <h3 class="panel-title">Or make a new link</h3>
    <p class="body-2">
      Each link works once, within 24 hours, and a new one cancels the old. To make one, run this on the
      machine running the manager, then open the link it prints:
    </p>
    <pre data-testid="signin-command">{command}</pre>
    <p class="body-2 muted">Leave out sudo if your user is in the docker group.</p>
  </div>
</section>

<style>
  .signin {
    display: flex;
    flex-direction: column;
    gap: 16px;
    max-width: 900px;
  }
  .head {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .panel {
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
</style>
