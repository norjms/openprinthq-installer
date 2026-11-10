<script>
  // What to do when this browser is not signed in to the installer (V1-MGR-06): open the sign-in link
  // from the manager's log, or make a new one on the host. A link that did not work says so first.
  import ErrorBox from './ErrorBox.svelte';
  import { LINK_COMMANDS } from './session.svelte.js';

  /** @type {{ error?: { code: string, message: string, check?: string[], detail?: string } | null }} */
  let { error = null } = $props();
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
      Each time the manager starts while no browser is signed in, it writes a line starting with Sign in to
      the installer. On the machine running the manager:
    </p>
    <pre data-testid="signin-logs-command">docker logs artisanhub-manager</pre>
    <p class="body-2">
      Replace &lt;this machine&gt; in the link with this computer's name or address on your network, as in the
      address bar now.
    </p>
  </div>

  <div class="panel">
    <h3 class="panel-title">Or make a new link</h3>
    <p class="body-2">
      Each link works once, within 24 hours. To make a new one, run this on the machine running the manager,
      then open the link it prints:
    </p>
    <pre data-testid="signin-command">{LINK_COMMANDS[0]}</pre>
    <p class="body-2">With the compiled image of the manager, the command is:</p>
    <pre data-testid="signin-command-compiled">{LINK_COMMANDS[1]}</pre>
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
