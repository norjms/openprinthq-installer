<script>
  // The express install (B47, V2-EXPRESS-01): every component installed, and on this one page only what that
  // needs. The manager makes the same calls the step-by-step screens do; where a check fails it stops, and
  // the step-by-step screen there carries on.
  import { untrack } from 'svelte';
  import Icon from './Icon.svelte';

  /** @type {{ st: any, onsubmit: (body: Record<string, any>) => void }} */
  let { st, onsubmit } = $props();

  let f = $state({
    shop_name: untrack(() => st.access.shop_name) || '',
    away_from_home: 'true',
    hub_hostname: untrack(() => st.access.hub_hostname) || '',
    store_hostname: '',
    store_country: 'US',
    store_currency: 'USD',
    store_weight_unit: 'lbs',
    store_dimension_unit: 'in',
    store_taxes: false,
    store_public: true,
    store_tunnel: true,
    orcaslicer_desktops: '',
    /** @type {string[]} */
    crafts: [],
    username: '',
    name: '',
    email: '',
    password: '',
    password_again: '',
    cloudflare_token: '',
    resend_api_key: '',
    mail_sender: '',
    mail_test_to: '',
    backup_folder: '/srv/artisanhub-backups',
    backup_passphrase: '',
    backup_passphrase_again: '',
  });
  let mismatch = $state('');

  function submit(/** @type {SubmitEvent} */ e) {
    e.preventDefault();
    if (f.password !== f.password_again) {
      mismatch = 'The two passwords differ.';
      return;
    }
    if (f.backup_passphrase !== f.backup_passphrase_again) {
      mismatch = 'The two backup passphrases differ.';
      return;
    }
    mismatch = '';
    const { password_again, backup_passphrase_again, ...rest } = f;
    void password_again;
    void backup_passphrase_again;
    onsubmit({
      ...rest,
      away_from_home: f.away_from_home === 'true',
      store_country: f.store_country.trim().toUpperCase(),
      store_currency: f.store_currency.trim().toUpperCase(),
      store_tunnel: f.store_public && f.store_tunnel,
      orcaslicer_desktops: f.orcaslicer_desktops || null,
    });
  }
</script>

<form id="express-form" class="stack" data-testid="express-form" onsubmit={submit} autocomplete="off">
  <div class="panel hint">
    <Icon name="check" size={20} />
    <p class="body-2">
      Everything is installed: the hub, the farm, OpenPrintHQ Link, the store, Spoolman, the OrcaSlicer
      desktop, email, the sign-in and the proxy. Fill in what they need and the installer checks each answer,
      then installs. Anything left blank that can wait is asked again on the step-by-step screens.
    </p>
  </div>

  <fieldset class="stack-sm">
    <legend class="panel-title">Your hub</legend>
    <div class="field">
      <label for="x-shop">Your shop's name</label>
      <input id="x-shop" bind:value={f.shop_name} required maxlength="120" autocomplete="organization" />
    </div>
    <div class="field">
      <label for="x-away">Where people use the hub</label>
      <select id="x-away" bind:value={f.away_from_home}>
        <option value="true">Away from home too, over the internet</option>
        <option value="false">Only at home or in the workshop</option>
      </select>
    </div>
    <div class="field">
      <label for="x-hub">The hub's name</label>
      <input id="x-hub" bind:value={f.hub_hostname} required placeholder="hub.example.org" />
      <p class="help">{st.access.dns_help.title}</p>
    </div>
  </fieldset>

  <fieldset class="stack-sm">
    <legend class="panel-title">Your store</legend>
    <div class="field">
      <label for="x-store">The store's name</label>
      <input id="x-store" bind:value={f.store_hostname} required placeholder="shop.example.org" />
    </div>
    <div class="field-row">
      <div class="field">
        <label for="x-country">Country (and state)</label>
        <input id="x-country" bind:value={f.store_country} placeholder="US:IA" />
      </div>
      <div class="field">
        <label for="x-currency">Currency</label>
        <input id="x-currency" bind:value={f.store_currency} placeholder="USD" />
      </div>
      <div class="field">
        <label for="x-weight">Weight unit</label>
        <select id="x-weight" bind:value={f.store_weight_unit}>
          <option value="lbs">lbs</option><option value="oz">oz</option>
          <option value="kg">kg</option><option value="g">g</option>
        </select>
      </div>
      <div class="field">
        <label for="x-size">Size unit</label>
        <select id="x-size" bind:value={f.store_dimension_unit}>
          <option value="in">in</option><option value="cm">cm</option><option value="mm">mm</option>
          <option value="m">m</option><option value="yd">yd</option>
        </select>
      </div>
    </div>
    <label class="check"><input type="checkbox" bind:checked={f.store_taxes} /> Charge sales tax</label>
    <label class="check"
      ><input type="checkbox" bind:checked={f.store_public} /> Customers reach the store from the internet</label
    >
    {#if f.store_public}
      <label class="check"
        ><input type="checkbox" bind:checked={f.store_tunnel} /> Through a Cloudflare Tunnel, with no port to open
        on your router (recommended)</label
      >
    {/if}
  </fieldset>

  <fieldset class="stack-sm">
    <legend class="panel-title">Your login</legend>
    <p class="help">The owner's login for the hub, the farm, the store and everything else here.</p>
    <div class="field-row">
      <div class="field">
        <label for="x-user">Username</label>
        <input id="x-user" bind:value={f.username} required autocomplete="username" />
      </div>
      <div class="field">
        <label for="x-name">Your name</label>
        <input id="x-name" bind:value={f.name} required autocomplete="name" />
      </div>
    </div>
    <div class="field">
      <label for="x-email">Email</label>
      <input id="x-email" type="email" bind:value={f.email} required autocomplete="email" />
    </div>
    <div class="field-row">
      <div class="field">
        <label for="x-pass">Password</label>
        <input id="x-pass" type="password" bind:value={f.password} required autocomplete="new-password" />
      </div>
      <div class="field">
        <label for="x-pass2">Password again</label>
        <input
          id="x-pass2"
          type="password"
          bind:value={f.password_again}
          required
          autocomplete="new-password"
        />
      </div>
    </div>
  </fieldset>

  <fieldset class="stack-sm">
    <legend class="panel-title">Cloudflare</legend>
    <div class="field">
      <label for="x-cf">API token</label>
      <input id="x-cf" type="password" bind:value={f.cloudflare_token} autocomplete="off" />
      <p class="help">
        A token with DNS edit on your domain (and Cloudflare Tunnel edit, for a store through a tunnel). With
        it the installer makes every DNS record itself.
      </p>
    </div>
  </fieldset>

  <fieldset class="stack-sm">
    <legend class="panel-title">Email (Resend)</legend>
    <div class="field">
      <label for="x-resend">API key</label>
      <input id="x-resend" type="password" bind:value={f.resend_api_key} autocomplete="off" />
    </div>
    <div class="field-row">
      <div class="field">
        <label for="x-sender">Sender</label>
        <input id="x-sender" bind:value={f.mail_sender} placeholder="OpenPrintHQ <hub@example.org>" />
      </div>
      <div class="field">
        <label for="x-test">Send a test to</label>
        <input
          id="x-test"
          type="email"
          bind:value={f.mail_test_to}
          placeholder={f.email || 'you@example.org'}
        />
      </div>
    </div>
  </fieldset>

  <fieldset class="stack-sm">
    <legend class="panel-title">Backups</legend>
    <div class="field">
      <label for="x-folder">Where backups go</label>
      <input id="x-folder" bind:value={f.backup_folder} />
      <p class="help">
        A folder on this machine. A bucket or an SFTP server can be chosen later, on the summary.
      </p>
    </div>
    <div class="field-row">
      <div class="field">
        <label for="x-bpass">Passphrase</label>
        <input id="x-bpass" type="password" bind:value={f.backup_passphrase} autocomplete="new-password" />
      </div>
      <div class="field">
        <label for="x-bpass2">Passphrase again</label>
        <input
          id="x-bpass2"
          type="password"
          bind:value={f.backup_passphrase_again}
          autocomplete="new-password"
        />
      </div>
    </div>
    <p class="help">Keep the passphrase safe: a backup cannot be restored without it.</p>
  </fieldset>

  <fieldset class="stack-sm" data-testid="express-crafts">
    <legend class="panel-title">What your shop makes</legend>
    <p class="help">
      3D printing is always part of the hub. Choose any other crafts, so the hub shows their tools.
    </p>
    <label class="check"><input type="checkbox" checked disabled /> 3D Printing (always)</label>
    {#each st.components?.crafts ?? [] as c (c.name)}
      <label class="check">
        <input type="checkbox" name="x-crafts" value={c.name} bind:group={f.crafts} />
        <span><b>{c.title}</b>: {c.about}</span>
      </label>
    {/each}
  </fieldset>

  <fieldset class="stack-sm">
    <legend class="panel-title">OrcaSlicer desktop</legend>
    <div class="field">
      <label for="x-orca">Who uses each desktop</label>
      <select id="x-orca" bind:value={f.orcaslicer_desktops}>
        <option value="">The installer decides from this machine's memory (recommended)</option>
        <option value="per-person">A desktop for each person</option>
        <option value="shared">One desktop everyone shares</option>
      </select>
    </div>
  </fieldset>

  {#if mismatch}<p class="chip warn" role="alert" data-testid="express-mismatch">{mismatch}</p>{/if}
</form>
