# Installer v2 requirements

v2 adds what decision 43 holds back from v1: the store (WordPress and WooCommerce), Cloudflare automation, email,
the add-on handoffs, and managed WordPress updates. The decisions behind each section are named in its heading;
round 28 of the decision log records how v2 reads them. v0 and v1 requirements stay in force; v2 builds on them,
on the branch stacked on v1 (`feat/v1-license`).

## How to read this

Same as v1: each requirement has an ID, the requirement, and how it is verified (unit, ui, e2e-docker, build).
`unit` runs over the fakes in `backend/tests/support`; `e2e-docker` runs real containers on the dev box; a
third-party API that cannot run locally (Cloudflare, Resend) is checked against fakes that answer as it does
(decision 46), and also live, against the real service, when its key is given to the e2e run
(`tests/test_v2_e2e_cloudflare.py`, `tests/test_v2_e2e_mail.py`), with throwaway names only.

## STORE: WordPress and WooCommerce (decisions 21 to 27)

| ID | Requirement | Verified by |
|---|---|---|
| V2-STORE-01 | The interview asks about the store with three answers: "Install it for me" (a WordPress and WooCommerce store the installer runs), "I already run it" (an existing WooCommerce) and "Skip it", whose consequence says the hub then keeps no store and that Shopify and Etsy stay the way to sell without a site. | unit, ui |
| V2-STORE-02 | Installed, the store has its own public name (round 28), asked with the store's title, country, currency, weight and dimension units and whether customers reach it from the internet; the store needs the proxy the installer runs. | unit, ui |
| V2-STORE-03 | Installed: a pinned MariaDB and a pinned WordPress, each with its own volume, on the stack network, nothing published but through the proxy; the database password, the administrator's first password and WooCommerce's REST keys are generated into the secret store; WordPress keeps its own salts in its volume. | unit, e2e-docker |
| V2-STORE-04 | The installer sets WordPress up with WP-CLI, with nothing for the user to do: core installed at the store's name, the pinned WooCommerce installed and activated, the store's country, currency, units and tax setting from the interview, pretty permalinks so the REST API works, and the hub's connector placed in `mu-plugins`, made for this installation's hub. Running it again changes nothing that is already right. | unit, e2e-docker |
| V2-STORE-05 | The installer makes WooCommerce REST keys for the hub and a signed order webhook to the hub, and gives the hub its store connection (`woo`) with them, so the user never sees a key. The hub reaches the store at its own name on the stack network, through the proxy, and the store reaches the hub's webhook on the stack network; neither needs the internet. | unit, e2e-docker |
| V2-STORE-06 | The proxy the installer runs serves the store's name to WordPress with its own certificate: from Let's Encrypt when customers reach it from the internet (checked in DNS first, as V1-PROXY-08), from the installation's own authority otherwise. A hub used only at home keeps its own certificate. | unit, e2e-docker |
| V2-STORE-07 | The store's owner gets a one-time link to choose the WordPress administrator's password, as for the hub's owner (V1-AUTH-06); the installer never shows or keeps a password a person uses. | unit, e2e-docker |
| V2-STORE-08 | An existing WooCommerce is connected by a guided step: the store's address, a deep link to its REST key page, the key and secret pasted back, verified with a real call; the installer then makes the order webhook to the hub's public address and offers the connector, made for this hub, as a download. | unit, ui |
| V2-STORE-09 | Backups hold the store's database and, in the full tier, its `wp-content`; a restore loads them before WordPress first starts, and a new store name is set in WordPress. | unit |
| V2-STORE-11 | The hub's connection to a store the installer runs never checks the certificate, public store or not: it reaches the store's name through the proxy on the stack network, where the proxy answers with the installation's own certificate (B22). A store the owner runs elsewhere is still checked. | unit |
| V2-STORE-12 | A store customers reach from the internet, directly or through a Cloudflare Tunnel, is checked from outside once installed (step `reach.store`): the installer keeps a one-time code in the store, answered by a mu-plugin of its own until it expires after 30 minutes, and shows the store's address with it to open from a device outside the network; the step passes once the store has received it, and says whether it came through Cloudflare. With a reachability checker configured (V2-CF-05), the checker opens it. | unit, e2e-docker |
| V2-FARM-01 | ArtisanHub Farm's printer catalog (`ctl_framework.sql` from artisan-hub-farm, copied by `tools/farm_catalog.py` with the farm commit on its first line) is loaded into the farm engine's database, as the farm's own role, every time the farm is applied, so a new installation lists every OrcaSlicer printer under Add a printer and an update brings the new catalog (B23). | unit, e2e-docker |
| V2-STORE-10 | Managed WordPress allows plugins and themes the owner adds (round 28): setting the store up again never deactivates or removes a plugin or theme. | unit |

## CF: Cloudflare (decisions 14, 15, 17 and 89)

| ID | Requirement | Verified by |
|---|---|---|
| V2-CF-01 | Cloudflare is optional and recommended. With a scoped API token (Zone DNS edit on the zones in use), checked against Cloudflare's token verify and zone listing, the installer finds the zone of each public name. | unit |
| V2-CF-02 | With Cloudflare, the installer creates or updates the DNS records the installation needs: the hub's name when used away from home, the store's name, and the email records (V2-MAIL). Without it, the same records are shown to copy, and each is checked by a DNS lookup. | unit, ui |
| V2-CF-03 | With Cloudflare, the managed proxy gets its certificates by the DNS challenge, so no port has to be open for a certificate. | unit, e2e-docker (live) |
| V2-CF-04 | Cloudflare Tunnel, for a storefront with no port open on the router: the installer runs `cloudflared` on the stack network, and the tunnel sends the store's name to `store-wordpress:80`; nothing is published on the host for the store. How the tunnel is made is V2-CF-07 (until round 37 the owner made it in Cloudflare and pasted its token). | unit |
| V2-CF-05 | The public reachability check (decision 17): a small self-hostable service and the installer's client, with the hardening of decision 17. The installer uses it only when a checker address is configured; none is configured by default until the owner hosts one. | unit |
| V2-CF-07 | The installer makes the store's tunnel itself, with the Cloudflare API token of `dns.cloudflare`, which a tunnel makes required and which must then also hold Account, Cloudflare Tunnel, Edit (checked by listing the account's tunnels, `CF_TUNNEL_NOT_ALLOWED` otherwise). At apply it finds or makes the tunnel `artisanhub-<install ID>` in the account of the store's domain, configured in Cloudflare; routes the store's name to the store and anything else to a 404; replaces the name's A, AAAA or other CNAME records with a proxied CNAME to the tunnel; and runs `cloudflared` with the tunnel's token from the API. Nothing is set up by hand in Cloudflare Zero Trust. | unit |
| V2-CF-06 | The store question offers how customers reach a public store: through a Cloudflare Tunnel (V2-CF-04), chosen by default, or directly, with the owner's router forwarding ports 80 and 443 to this machine. | ui |

## MAIL: email (decisions 28 to 32)

| ID | Requirement | Verified by |
|---|---|---|
| V2-MAIL-01 | The interview asks how the hub and the store send email: Resend (recommended), the user's own SMTP server, or not yet. | unit, ui |
| V2-MAIL-02 | Resend: with the user's API key, the installer adds the sending domain, shows or creates (V2-CF-02) its DNS records, polls until Resend reports it verified, then sends a real test message to an address the user gives. While it is not verified, the step card counts down to its next check and makes it on its own, every 15 seconds for up to ten minutes, with the API key kept from the first check (B21). | unit, ui |
| V2-MAIL-03 | Own SMTP: host, STARTTLS port (the hub sends only with STARTTLS), user, password and from address; a real message with a code is sent and the user enters the code to confirm it arrived; SPF, DKIM (at the usual selectors) and DMARC on the from domain are checked at the same time; Gmail and Microsoft app passwords get the throttling warning. | unit, e2e-docker (live) |
| V2-MAIL-04 | The hub sends through the chosen service, and the managed WordPress's mail is wired to it by an mu-plugin, with no SMTP plugin and nothing to configure. | unit, e2e-docker |
| V2-MAIL-05 | DMARC is created (or shown) at monitor only (`p=none`) beside SPF and DKIM. | unit |

## ADD: add-on handoffs (decision 19)

| ID | Requirement | Verified by |
|---|---|---|
| V2-ADD-01 | For each companion (the Orca add-on, the browser add-on and the phone app), the summary offers a step. For the Orca add-on and the phone app it mints a key in the hub, with the scopes each needs (the phone app's bound to the first install that uses it), and shows it once with a copy button and the hub's address. The browser add-on's key is a person's own (the hub's `clip` scope works only for a signed-in person's key), so its step links to the hub's Add-on page where it is made (round 28). | unit, ui |
| V2-ADD-02 | The step stays pending until the hub reports the key's first authenticated use, then passes on its own; a key can be replaced, which revokes the old one. | unit |

## UPD: managed WordPress updates (decision 24)

| ID | Requirement | Verified by |
|---|---|---|
| V2-UPD-01 | The manager checks the store's WordPress, WooCommerce and the plugins it installed for updates; minor and security releases apply automatically, major ones wait for the owner on the summary. While a major release waits, the newest release of the branch installed still applies automatically: WP-CLI offers only the newest of all, so the check asks WordPress.org for the branch's own. | unit, e2e-docker |
| V2-UPD-02 | Before any update, the manager snapshots the store's database and `wp-content`; a failed update rolls back on its own, and the summary offers a one-click rollback to the last snapshot. | unit, e2e-docker |
| V2-UPD-03 | Updates only touch a store the installer installed (decision 25). | unit |

## ORCA: OrcaSlicer (round 30)

ArtisanHub Farm slices with one slicer, OrcaSlicer, unmodified from its official release, and the installer can
add the same OrcaSlicer as a desktop in the browser (linuxserver.io's image in the ArtisanHub look,
`norjms/artisanhub-orcaslicer`, amd64 only). The two run one version.

| ID | Requirement | Verified by |
|---|---|---|
| V2-ORCA-01 | The interview asks about the OrcaSlicer desktop whichever the farm is, with "Install it" (not marked recommended) and "Not now", whose consequence says OrcaSlicer still slices on the server; left unanswered it is not installed. It needs the proxy the installer runs (`ORCASLICER_NEEDS_MANAGED_PROXY`). ArtisanHub Farm installs on ARM too, its slicer being built for it. The desktop is not offered on ARM, linuxserver.io publishing it for amd64 only: preflight says so (`PRE_ARCH_ARM_NO_ORCASLICER`), the question is not asked, and "Install it" sent there is refused (`ORCASLICER_NOT_ON_ARM`). | unit, ui |
| V2-ORCA-02 | The desktop runs from `ghcr.io/norjms/artisanhub-orcaslicer` (linuxserver.io's image in the ArtisanHub look), pinned by digest, at `/apps/orcaslicer` of the hub's name (`SUBFOLDER`, the path forwarded whole), hardened (`HARDEN_DESKTOP`), with the ArtisanHub page (`DASHBOARD=artisanhub-dashboard`), its settings in a volume at `/config`, on no host port, with enough shared memory for its browser engine; the proxy asks Authelia before every request and only the owners (`hub-admins`, `openprinthq-owners`) and the people in `orcaslicer-users` get in; anyone else signed in is sent to the sign-in's "no access" page. Without it nothing of it is installed or routed. | unit, e2e-docker |
| V2-ORCA-03 | An installed ArtisanHub Farm is told the desktop's address and the print host the desktop sends plates to, through the proxy (V2-ORCA-06); the full backup keeps the desktop's settings. | unit, e2e-docker |
| V2-MODELS-01 | Every installation has the model library (round 34, B24); it is never a question. The summary gives its address, `/apps/models/` under the hub's name. | unit |
| V2-MODELS-02 | It runs `ghcr.io/norjms/gyroidhub` (GyroidVault converted for ArtisanHub by a script, built from a release tag), pinned by digest, after the hub, on no host port unless an existing proxy forwards to it. It mounts the hub's library read-only, so the hub stays the only writer, and keeps its own data in a volume of its own. Every proxy, the one the installer runs or the user's, sends `/apps/models` to it whole. Apply waits until it answers (`MODELS_UNREACHABLE`). | unit |
| V2-MODELS-03 | It signs people in through Authelia, with an OIDC client of its own and a secret of its own; it has no accounts of its own, open registration is off and nothing shows without signing in. The hub's admins get its admin role and everyone else may browse. For a hub used at home it trusts the installation's own authority. | unit |
| V2-MODELS-04 | A full backup keeps its data (its index, thumbnails and settings); the models themselves are the hub's library. | unit |
| V2-ORCA-05 | Who besides the owners may open the desktop is a permission of its own: the LLDAP group `orcaslicer-users`, made at install and on every apply, so an existing installation gets it too, and never the hub's or the farm's users. With the desktop installed the hub is told the group (`HUB_ORCASLICER_GROUP`), and its owner turns it on or off per person on People, which adds the person to the group or takes them out; owners always get in. Without the desktop the hub is not told, and shows no such switch. | unit, e2e-docker |
| V2-ORCA-04 | The farm's slicing service and the desktop are pinned at one OrcaSlicer version: a test refuses two, and `tools/orcaslicer_bump.py` moves the version and both digests together (the desktop at its newest `<version>-lsN` build) and refuses a version either image lacks. | unit |
| V2-ORCA-06 | The desktop is on a network of its own (`ahi-<install>-orcaslicer-net`), made and labelled like the stack network and internal, so it has no route to the internet, and never on the stack network: the database, LLDAP, Authelia, Spoolman, the farm's services and the hub are not reachable from it, by name or address. Only the proxy joins it, where the hub's name is the proxy, and nothing of it is published on the host. The proxy refuses every request from that network's subnet on the hub's name but the farm's print host (`/apps/farm/printhost/`), and serves the print host to it, and to nothing else, over plain HTTP on port 8480 of the hub's name, which is never published: that is the address the farm is told (`OPHQ_ORCASLICER_PRINTHOST_URL`), and the farm checks the print host's own key. The picture goes over the websocket the proxy forwards (`SELKIES_MODE=websockets`), with no switch to WebRTC. An apply moves an existing desktop off the stack network onto its own, makes a network made otherwise again, and records the network's subnet for the proxy each time, so a restore of an older backup ends the same way; an unreadable subnet stops the apply (`ORCASLICER_NETWORK_UNREADABLE`). | unit, e2e-docker |
| V2-ORCA-07 | Every desktop's mounts come from one function, `manager.desktop_mounts.desktop_mounts(plan, secrets, person, groups)`; nothing else builds a desktop's mount list. The shared desktop keeps its settings volume at `/config` and has, under `/config/Files` (the folder Selkies' file panel serves, `FILE_MANAGER_PATH`, so uploads from the browser land there and downloads come from it): the hub's library read-only at `Library` (the volume GyroidHub reads, so hub and GyroidHub files both), and the outbox `ahi-<install>-orcaslicer-outbox` read-write at `Send to hub`. OrcaSlicer's own file dialogs have bookmarks for Files, Library, Exports and Send to hub, and export to `Exports` by default (the image). Names that become volume names (a person's uid, a share's slug) are lower-case `[a-z0-9][a-z0-9_.-]{0,62}` or stop with `ORCASLICER_NAME_INVALID`. | unit, e2e-docker |
| V2-ORCA-08 | With the desktop installed, the hub's worker, and nothing else besides the desktop, mounts the outbox read-write at `/srv/orcaslicer-outbox/shared` and is told `HUB_ORCASLICER_OUTBOX=/srv/orcaslicer-outbox`; it takes model files saved there into the library, credited to the OrcaSlicer desktop, and moves anything it refuses into `Not sent` with a note of why (the hub). The full backup keeps the outbox. Without the desktop there is no outbox and the hub is not told. | unit, e2e-docker |

## SIGN: the sign-in's look (the retheme)

| ID | Requirement | Verified by |
|---|---|---|
| V2-SIGN-01 | Authelia runs from ArtisanHub's sign-in image, `ghcr.io/norjms/artisanhub-auth-portal`, pinned by digest: the same Authelia release as before (4.39.28), with only its web portal converted to the ArtisanHub look by the image's own conversion script. Its server, API and configuration are Authelia's, so signing in works as before. | unit, e2e-docker |
| V2-SIGN-02 | The sign-in page names the installation: the installer writes `assets/locales/en/install.json` (the first team's name, or the hub's name) beside Authelia's configuration and sets `server.asset_path` to that folder. It holds nothing secret. | unit, e2e-docker |
| V2-SIGN-03 | Someone signed in whom Authelia refuses at the proxy (the OrcaSlicer desktop) is sent to the sign-in's "no access" page, which names what they tried to open, rather than a bare 403. | unit |
| V2-SIGN-04 | "Forgot your password?" on the sign-in page opens the hub's own reset page: Authelia's `authentication_backend.password_reset` is `disable: false` with `custom_url` `https://<hub name>/account/password`, so Authelia registers none of its own reset endpoints, and password changes stay off. The hub emails a one-time link (30 minutes, works once) when its mail is set up and otherwise says to ask the hub's owner. | unit, e2e-docker |

## LIC: the license agreement's terms (B12 to B17, round 31)

| ID | Requirement | Verified by |
|---|---|---|
| V2-LIC-01 | The agreement names James Norman as the developer and owner of the installer, the hub and ArtisanHub Farm without limiting what the AGPL gives for the hub and the farm; reserves the right to change the terms, binding only once accepted; says what is sent when it is accepted; and caps liability at 1 US dollar for someone who paid nothing. | unit |
| V2-LIC-02 | The text in force is the one published on GitHub (`AHI_LICENSE_URL`, read at most hourly, the last good copy kept in the data volume), or the copy shipped with the build; a text that is not the agreement (no title or version line, or too large) is never taken. | unit |
| V2-LIC-03 | A new text is asked again: until it is accepted, the screens show only the agreement, saying the terms have changed, and no call under the install API changes anything; every acceptance is kept. The accept bar stays in view whatever the text's length. | unit, ui |
| V2-LIC-04 | Each acceptance is sent to the record service (`AHI_LICENSE_RECORD_URL`) with the installation's fingerprint (a one-way hash of its install ID and Docker's identifier for the machine) and nothing else; the screen says so before accepting. The record service (the Cloudflare Worker in `tools/acceptance_worker`) commits exactly that to a private GitHub repository and answers with a signed receipt. | unit, ui |
| V2-LIC-05 | The agreement can be accepted only while the record service can be reached: an acceptance counts only once the service has recorded it and its receipt checks against the public key shipped with the installer. With no service, no answer, an error, or a receipt that does not check, nothing is accepted and the installer cannot go on (`LICENSE_NOT_RECORDED`). | unit, ui |

## LOOK: the shared look (retheme, artisanhub-ui 0.1.0)

Every ArtisanHub app takes one look, from the shared package `artisanhub-ui` (MIT, tag v0.1.0). The installer
already had it; it takes the package's fonts and contrast values, and the pages served without its screens take
the installer's styles.

| ID | Requirement | Verified by |
|---|---|---|
| V2-LOOK-01 | The installer's screens name Manrope (text), Sora (titles) and JetBrains Mono (code) and never download a font; secondary and muted text under 18px is 0.85 white, and every chip, badge and banner lays its tint over the dark underlay (`--chip-underlay`), so their text keeps 4.5:1 over the page's lightest stop. Every screen still fits 1920 x 1080 and 1280 x 860 with no page scroll. | unit, ui |
| V2-LOOK-02 | When the hub's name gets no answer behind the proxy the installer runs (502, 503, 504), Caddy serves the installer's own page from its config volume, with the status Caddy got, the name and the time, and never caches it. For a name used only at home it links to the installer on the same machine; otherwise it says where the installer is. Every request is rewritten to that one file, and the page loads nothing. | unit, e2e-docker, ui |
| V2-LOOK-03 | While an apply runs on an installation whose proxy is already up, the same answer is a "starting up" page (503) listing which parts are ready, starting or waiting and refreshing on its own; it is written as the apply moves and removed when it ends, and a page that cannot be written never fails the apply. A first install, or a proxy the user runs, gets none. | unit, e2e-docker, ui |
| V2-LOOK-04 | The manual install guide (V1-DOC-01) is also generated as one web page in the installer's styles, loading nothing: a sidebar of its parts, one part at a time with the previous and next, every part shown when printed; the guide's text can never become markup. | unit, ui |

## OWNER: the person's own login, and everything asked before the install (round 38)

| ID | Requirement | Verified by |
|---|---|---|
| V2-OWNER-01 | The first step before the install is the person's own login: a username (3 to 32 lower-case letters, digits, dots, dashes or underscores, starting with a letter; never one of the installer's own accounts), their name, their email and a password of at least 12 characters, typed twice. The installer makes that login in LLDAP with the password, in hub-admins and hub-users (and the farm's owners when it runs the farm), makes it the store's WordPress administrator with the same username, email and password, and the farm's owner by its email. The password is kept encrypted only until the install finishes, then deleted; a later apply leaves every password as it is. A forgotten password is chosen again from the hub's or WordPress's own one-time page. | unit, ui, e2e-docker |
| V2-OWNER-02 | Before any key is asked, the screens show the outside accounts the choices need, each with why, where to make it and what to do there, and whether the installation needs it: Cloudflare (needed for a tunnel, with the token's permissions), Resend or the person's mail server, somewhere off this machine for backups, and payments for a store. Changing the choices shows them again. | unit, ui |
| V2-OWNER-03 | Everything a person gives is asked before the install, backups included (they can still be set up or changed from the summary). When the install finishes, the checks that need nothing from the person run on their own (the store's connection), and when backups were set up and none has run, the first one starts. What is left on the summary needs the running system: signing in, adding printers, the outside checks and the keys for devices. | unit |

## Out of scope for v2

- Hosting anyone's WordPress (non-goal) and the hosted control plane.
- Shopify and Etsy connections in the installer (the hub's own settings are the path).
- An existing WordPress's updates (decision 25), an existing MySQL or MariaDB for the store (decision 12 applies
  later), and a store behind a proxy the user runs.
