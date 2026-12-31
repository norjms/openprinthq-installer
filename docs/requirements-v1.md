# OpenPrintHQ installer: v1 requirements

Status: **Confirmed 2026-11-09** by merging pull request #3. IDs are stable: a requirement may be reworded
or withdrawn, never renumbered, and a withdrawn ID is never reused.

Scope (decision 42): preflight, farm choice, the hub and its database, Spoolman, reverse proxy and TLS,
signing in (Authentik until round 29, then Authelia with LLDAP), and backup and restore. v0's requirements
stay in force; v1 builds on them.

Sources: `docs/installer-decision-log.md` and `PROJECT_INSTRUCTIONS.md` in `artisan-hub-master`. Decision
numbers are given where a requirement implements one. The questions asked when this was drafted were
answered on 2026-11-09 and are recorded as decisions 80 to 89; the answers are listed at the end.

## How to read this

The same conventions as v0: IDs of the form `V1-<AREA>-<NN>` (AREA is upper case letters only), tests
reference them with `@pytest.mark.req` or a Playwright `@V1-...` tag, and the traceability report covers
both lists. Verification kinds are as in v0, plus **hub** (tests in the `artisan-hub` repository, run by
its own CI before it publishes an image) and **hub-image** (the installer's own checks in
`tools/hub_contract/`, run by `scripts/ci/hub.sh` with pytest inside the pinned hub image, with no network,
so the code they test is exactly the code the installer deploys; their results go into this report).

## What the hub looks like today

Read from the hub's code before writing this list. Each point below drives requirements in the HUB area.

1. The hub is built from source on its host; there is no published image the installer could pull.
2. The farm is inferred per team from which connections exist. Invariant 1 says it must be chosen
   explicitly, and that inference is what allowed the double-tracking bug.
3. Connected services can be set through the hub's API with a scoped API key, but a fresh hub has no team,
   no user and no key, so nothing outside the hub can perform first setup.
4. Many configuration defaults are the current deployment's own addresses. A third-party install must never
   inherit them, and they also block the public flip.
5. Sign-in is only through Authentik (OIDC). The first person in the configured admin group becomes owner.
6. Schema migrations run at hub startup. The hub has no backup feature of its own.

## ENV: environments (decision 79)

| ID | Requirement | Verified by |
|---|---|---|
| V1-ENV-01 | Every test that needs a running service creates its own throwaway instance (hub, Postgres, Spoolman, Authentik, proxy, ACME test server) on isolated, labelled networks, and removes it afterwards. No test contacts an existing homelab service. | e2e-docker |
| V1-ENV-02 | The repository holds no internal addresses or hostnames of the current deployment. A test scans every tracked file for private address ranges and the deployment's own domains and fails on any hit outside an allowlist of documentation examples. | unit |
| V1-ENV-03 | Hub changes are made in a separate clone of `artisan-hub` and land there by pull request. The installer's CI never builds from, deploys to or reads the shared hub working tree or the production host. | ci |

## MGR: the manager at runtime

| ID | Requirement | Verified by |
|---|---|---|
| V1-MGR-01 | The manager starts from one documented `docker run` with only its data volume and the Docker socket, listening on 18367. Everything else it needs is pulled. | e2e-docker |
| V1-MGR-02 | The plan and the interview's progress persist in the data volume. Restarting the manager, or refreshing the browser, resumes the interview where it was. | e2e-docker |
| V1-MGR-03 | Secrets persist in the data volume in a file readable only by the manager, never in the plan, never in logs and never in API responses (which say only whether a secret is set). | unit |
| V1-MGR-04 | The interview is a state machine over the plan, exposed under `/api/v1/install/` with a stability guarantee. The UI is only a client of it. | unit |
| V1-MGR-05 | Apply reports progress step by step and, if the manager restarts mid-apply, resumes without repeating finished work. | e2e-docker |
| V1-MGR-06 | The manager's screens and API need its own service account sign-in, made by the manager itself with nothing to create by hand: a one-time link from its log or a host command signs a browser in, and scripts use its API token. Only `/health` and the sign-in calls are open. | unit, build, ui |
| V1-MGR-07 | Host commands run in the manager's container, from the source and the compiled image, make a new sign-in link, make a new API token (the old one stops working) and sign every browser out; a browser can sign itself out or sign out everywhere. | unit, build, ui |

## LIC: the installer's license agreement (B9, decision 134)

| ID | Requirement | Verified by |
|---|---|---|
| V1-LIC-01 | Once signed in, the first screen is the installer's license agreement and the open-source software the installer can set up, each with its license and a link; the API serves both, and the compiled image carries the text. | unit, build, ui |
| V1-LIC-02 | Until the agreement is accepted, no call under the install API changes anything (`403` `LICENSE_NOT_ACCEPTED`), restores included; reading is open. Accepting records the version, the text's SHA-256, the time and the sign-in used, in the data volume. | unit, ui |
| V1-LIC-03 | The agreement is accepted once per text: accepting the same text again keeps the first record, and only a record with a valid signed receipt counts (V2-LIC-05), so one kept before round 33 is asked again. A new text is asked again (V2-LIC-03, replacing "an earlier version is not asked again"). | unit, ui |

## UI: interview screens

| ID | Requirement | Verified by |
|---|---|---|
| V1-UI-01 | The interview runs in order: the hub (the shop's name, whether the hub is used away from home, and its name, with the recommendation to keep the domain's DNS on Cloudflare and what any other DNS host means by hand), then preflight, the three-way question for each component, the guide-and-verify steps, apply, summary (B34; there is no farm choice). | ui |
| V1-UI-02 | Every guide-and-verify step shows its explanation, deep link, any download, its fields and a verify button. A failure shows the catalogue message and what to check, never a raw error. | ui |
| V1-UI-03 | Deferred and failed deferrable steps are listed as pending on the summary and can be resumed from there. | ui |
| V1-UI-04 | Every screen is keyboard operable with labelled fields, and an automated accessibility check reports no serious or critical violations. | ui |
| V1-UI-05 | The manager serves the installer's screens from its own port, from the source and the compiled build, without catching `/api` or `/health`. | unit, build |
| V1-UI-06 | On the Install step every phase has its own progress bar (B10): the download phase by the bytes each image has downloaded, a phase waiting for a service by the time it is allowed, a phase that cannot measure itself as busy, and a finished one full, with a line saying what the running phase is doing. The overall bar counts the running phase's progress. A wait's seconds are real time, read from a clock so the checks' own time counts, and the screen counts them on every second between the manager's reports (B20). | unit, ui |

## PRE: preflight (decision 7)

| ID | Requirement | Verified by |
|---|---|---|
| V1-PRE-01 | Preflight runs before any question and checks: Docker Engine version, compose v2 version, CPU architecture, free disk where Docker keeps its data, whether ports 80 and 443 are free, and whether a printer address the user gives is reachable from the host. | unit, e2e-docker |
| V1-PRE-02 | Thresholds (decision 83, round 29): Docker 24.0 or newer, compose 2.20 or newer, amd64 or arm64 (everything installs on arm64, OpenPrintHQ Farm included since round 30), at least 20 GB free to install and 50 GB recommended, and at least 2 GB of memory with 4 GB recommended (measured, OPHQ-333). Below a floor blocks with a catalogue error; below a recommendation warns. | unit |
| V1-PRE-03 | Each check's result and catalogue code is recorded in the plan, shown with what to check, and can be run again. | unit |

## FARM: farm choice (decisions 8 to 10, invariant 1)

| ID | Requirement | Verified by |
|---|---|---|
| V1-FARM-01 | OpenPrintHQ Farm is the only farm (hub sha-8737ff4 on): there is no farm screen, OpenPrintHQ Farm is always a component question (install it, or connect the one you run, never skipped), and no screen names another farm. An interview saved at the old farm question goes on at the hub's questions with OpenPrintHQ Farm. | unit, ui |
| V1-FARM-02 | The installer sets the farm in the hub through the hub's setup API (V1-HUB-03). The hub never infers it (V1-HUB-02). | e2e-docker |
| V1-FARM-03 | A hub already set up with another farm is refused at apply with a catalogue error (`FARM_LOCKED`) that points at the hub's farm move; the installer never changes a hub's farm. | unit, e2e-docker |

## HUB: changes in the open hub (invariants 3 and 4)

Made in `artisan-hub` by pull request from a separate clone (decision 79), and tested there. The installer's
e2e suite then tests the same behaviour from outside, against the published image.

| ID | Requirement | Verified by |
|---|---|---|
| V1-HUB-01 | The hub's web and worker ship as one versioned image in GitHub Container Registry (decision 81), built by the hub's own CI on GitHub-hosted runners and pulled by digest. | hub, e2e-docker |
| V1-HUB-02 | The farm is an installation-level setting, set explicitly, replacing the inference. Connecting the other farm is refused. On upgrade, an existing installation's current effective farm is written as its explicit setting, so nothing changes for it. | hub, hub-image |
| V1-HUB-03 | A setup API under `/api/setup/v1`, with a stability guarantee, authenticated by a one-time setup token given to the hub at start: create the first team, set the farm, and mint a scoped API key for the installer. It refuses once setup is complete. The hub's own first-run page uses the same API, so the hub is complete without the installer. | hub, e2e-docker |
| V1-HUB-04 | No hub setting defaults to an address of the current deployment. A fresh hub given only a database, its secrets and its public URL starts cleanly; anything unset is simply not connected. | hub, hub-image |
| V1-HUB-05 | The hub's health endpoint reports database readiness and whether schema migrations have finished, so apply can wait on it. | hub, e2e-docker |
| V1-HUB-06 | The farm reports printers and jobs to the hub inside the stack (`HUB_INTERNAL_URL`), so alerts arrive whatever name, certificate or router is in front of the hub. The hub registers this with the farm by itself. | unit, e2e-docker |
| V1-SLICE-01 | Every installation's hub can slice: the farm's slicing image also runs the hub's slicer service, in a container of its own that only the hub and its worker have the token of, with no volume, no port and no capability. A team may still connect a slicer of its own. | unit, e2e-docker |

## DB: the hub's database (decision 12)

| ID | Requirement | Verified by |
|---|---|---|
| V1-DB-01 | Managed: the installer pulls a pinned Postgres, owns its volume, generates its admin password into the secret store, makes a role and a database in it for each of the hub, Authelia, LLDAP and the farm (round 29), and never publishes it outside the stack network. | e2e-docker |
| V1-DB-02 | Adopt an existing Postgres: a privileged credential is used once to create the database, user and password, verified by writing and reading a table, then discarded. It is never stored and never backed up. | e2e-docker |
| V1-DB-03 | Manual fallback: a guide step for creating the database and user by hand, verified the same way. | unit |

## SPOOL: Spoolman

| ID | Requirement | Verified by |
|---|---|---|
| V1-SPOOL-01 | Managed: a pinned Spoolman image with its own volume. | e2e-docker |
| V1-SPOOL-02 | Connect an existing Spoolman: the address is verified with a real API call. | e2e-docker |
| V1-SPOOL-03 | Spoolman is required (round 29): installed by the installer, or the user's own connected; it cannot be skipped. | unit, ui |
| V1-SPOOL-04 | The chosen Spoolman is registered in the hub through the hub's connection API, and the hub's own connection test passes. | e2e-docker |

## OPHQ: OpenPrintHQ, installed as the farm (decisions 121 to 127)

| ID | Requirement | Verified by |
|---|---|---|
| V1-OPHQ-01 | With OpenPrintHQ as the farm, the interview asks "I already run it" or "Install it for me" for it, and only then. Installed, it is OpenPrintHQ Farm, the public AGPL fork of OpenPrintHQ, served at `/apps/farm` of the hub's name with no name of its own (decisions 128, 129 and 133); the interview shows that address. It cannot be installed on arm64 (round 29). | unit, ui |
| V1-OPHQ-02 | Installed: OpenPrintHQ Farm's router, web app (built for `/apps/farm`), control-plane in single-tenant mode, one engine, the slicing service and go2rtc, each pinned, with their own volumes, and their databases in the stack's Postgres (round 29). No container gets the Docker socket, and only the router is ever published. The engine uses the installation's Spoolman. | unit, e2e-docker |
| V1-OPHQ-03 | Sign-in (round 29): the router sends people through Authelia's forward-auth, which lets in the hub's people and the farm's owners' group (V2-SIGN-06), the owner's login in the owners' group; the router hands OpenPrintHQ the person from Authelia's answer under the header names it reads, always set so nothing a client sends gets through. Requests carrying an OpenPrintHQ API key skip it and carry no identity. The control-plane gets requests without `/apps/farm`; the rest of the hub's name is the hub's. | unit, e2e-docker |
| V1-OPHQ-04 | The installer makes OpenPrintHQ's owner (the owner's login's address), mints a control-scope key for the hub, and connects the hub to OpenPrintHQ as its farm; the hub's own connection test passes. | unit, e2e-docker |
| V1-OPHQ-05 | No step asks to add printers and verify them (B41): printers are added from the installer's Printers page (V2-PRINT-01 to V2-PRINT-03). | unit |
| V1-OPHQ-06 | The path `/apps/farm` of the hub's name is sent to the farm's router, and `/authelia` to Authelia, by the managed proxy (Caddy), or by the configuration generated for an existing proxy (Caddy, nginx, Traefik, Nginx Proxy Manager). | unit |
| V1-OPHQ-07 | Backups hold OpenPrintHQ's two databases, and the full tier its engine's files; a restore loads them before OpenPrintHQ first starts. | unit |
| V1-OPHQ-08 | The farm's addresses for programs with a token of their own (the numbers for a Home Assistant, Homepage or Prometheus dashboard, and what the browser extension sends) are let through without a sign-in and without any name beside the token; the farm checks it. Every other open page of the farm stays behind the sign-in. | unit |

## PROXY: reverse proxy and TLS (decisions 13 and 16, invariant 9)

| ID | Requirement | Verified by |
|---|---|---|
| V1-PROXY-01 | The interview asks whether the hub will be used away from home. No: the hub stays LAN only and the public DNS and public TLS steps disappear. Yes: a public hostname is required. | unit |
| V1-PROXY-02 | Adopt an existing proxy: collect the external hostname and generate the configuration for Caddy, nginx and Traefik, plus written steps for Nginx Proxy Manager and NPMplus. Verified by a request through that hostname reaching the hub with a one-time token. | unit (golden), e2e-docker |
| V1-PROXY-03 | Managed proxy (decision 86, round 29): the installer runs a pinned Caddy, publishing only ports 80 and 443, with its whole configuration written by the installer into its volume and its admin API off. The manager is never routed through it. | unit, e2e-docker |
| V1-PROXY-04 | Public TLS: Caddy obtains each public name's certificate by ACME, over HTTP or by a DNS record at Cloudflare when the installer manages DNS there; a refused certificate stops apply with the reason from Caddy's log. A refusal under the authority's weekly limit is told apart (`PROXY_ACME_RATE_LIMITED`, B44): it says when the authority may be asked again, and not to check DNS or port 80. Tests point Caddy at a throwaway ACME test server, never at a real certificate authority. | unit, e2e-docker |
| V1-PROXY-05 | LAN-only TLS (decision 87): the installer creates a certificate authority for this install, issues the hub's certificate from it, gives it to Caddy, and offers the root certificate for download with trust instructions for each operating system. The authority's key lives in the secret store. | unit, e2e-docker |
| V1-PROXY-06 | Model uploads to the hub's own hostname are not limited by the proxy below the hub's own limit. Generated configuration sets it, and a 150 MB upload succeeds through the proxy. | unit (golden), e2e-docker |
| V1-PROXY-07 | Reachability without a hosted checker (decision 89): a one-line command to run from outside the network, carrying a one-time token; the hub echoing it back marks the step verified. Declaring the hub LAN only skips it. | unit |
| V1-PROXY-08 | Reached from away (B11): the access step checks the hub's name resolves and says plainly when it has no DNS record yet, without refusing it; with the managed proxy and Let's Encrypt, a name with no record fails its step with `PROXY_NAME_NOT_FOUND` before Let's Encrypt is asked, so failed tries do not count against its limits. | unit |
| V1-PROXY-09 | The certificate of a hub used only at home is renewed without anyone: in its last 30 days the manager issues it again from the same authority at night, once no backup is running, and gives it to the proxy. With fewer than three days left it does not wait for the night. Devices that trust the authority notice nothing. | unit |
| V1-PROXY-10 | Signing in works behind the user's own proxy whatever its certificate: the hub and the model library ask Authelia on the stack network, not through that proxy, which only browsers use. | unit |

## AUTH: signing in (decision 11; Authelia and LLDAP from round 29)

| ID | Requirement | Verified by |
|---|---|---|
| V1-AUTH-01 | Withdrawn in round 29: the installer no longer connects an Authentik the user runs (decision 148). | none |
| V1-AUTH-02 | Verified by a real sign-in: a test person signs in to the hub through Authelia and the hub reports the session and the right team role. | unit, e2e-docker |
| V1-AUTH-03 | Withdrawn in round 29, with V1-AUTH-01. | none |
| V1-AUTH-04 | Managed (round 29): the installer runs LLDAP and Authelia, their databases in the stack's Postgres, neither published nor given the Docker socket; it makes the groups and the hub's, Authelia's and the owner's logins in LLDAP, and writes Authelia's configuration with the hub as its OpenID Connect client. Running it again changes nothing. | unit, e2e-docker |
| V1-AUTH-05 | Signing in is always installed and is not a question (decision 80, round 29). | unit, ui |
| V1-AUTH-06 | The owner chooses the password of their login on the hub's own page, from a one-time link the hub gives the installer; the installer never sees or keeps it. Verified by the owner signing in to the hub. | unit, e2e-docker, ui |

## BACK: backup and restore (decisions 36 to 38)

| ID | Requirement | Verified by |
|---|---|---|
| V1-BACK-01 | The databases tier: the hub's Postgres dumped from a throwaway container on the stack network, plus Spoolman's data and Authelia's and LLDAP's databases when they are managed (round 29). | e2e-docker |
| V1-BACK-02 | The full tier adds the hub's data volume, and the managed proxy's certificates and ACME account (B44), so a restore does not ask the certificate authority again. The model files are not in this file but beside it (V1-BACK-09). | unit, e2e-docker |
| V1-BACK-03 | Scheduled backups (decision 88): nightly, keeping 7 daily and 4 weekly, to a host folder, an S3-compatible bucket or an SFTP server chosen at install (round 29). Failures appear in the UI with a catalogue code. | unit, e2e-docker |
| V1-BACK-04 | Restore asks what changed. A new hostname updates the hub's public URL, the proxy configuration and certificates, and Authentik's redirect URIs, and re-runs those verifications. | e2e-docker |
| V1-BACK-05 | The v1 flagship: install the full stack (managed Postgres, Spoolman, the proxy and signing in), back up the full tier, destroy, restore onto a new hostname, and a person can sign in and see their data. | e2e-docker |
| V1-BACK-06 | Restore refuses to overwrite a running stack unless the user confirms in the UI, and says what will be replaced. | unit, ui |
| V1-BACK-07 | The backup folder can be changed after install from the manager (decision 88). The new folder is checked by writing to it, the schedule continues there, and existing backups are moved or left where they are, as the user chooses, with the choice recorded. | unit, ui, e2e-docker |
| V1-BACK-08 | A restore on a machine that already runs the hub removes only what the backup can put back. The model files, and anything else the backup does not hold, stay as they are, and the restore page says so before anything changes. Making an old main server the standby keeps them too (V2-STBY-07). | unit, ui, e2e-docker |
| V1-BACK-09 | The model files are backed up with every nightly backup unless the owner turns them off: copied beside the backups by restic, encrypted with a key made from the backup key, whole the first time and after that only what is new or changed. The copies go with the backups they belong to. A restore brings back the copy that goes with the backup, in the apply and before the hub starts, and leaves files that are not in it. The Backups and Restore pages say what a backup holds, and a restore says so when it cannot read the copies. A standby server keeps the newest copy in place. | unit, ui, e2e-docker |
| V1-BACK-10 | Free space is checked before a backup, for this machine's own disk and for the first copy of the model files, and before a restore: a backup never fills the disk the hub runs on. | unit |
| V1-BACK-11 | A backup that fails, or model files that were not copied, reach the hub's owner as an alert, once the hub answers, and the next good one closes it. | unit |
| V1-BACK-12 | A backup made by a newer version than the installer's is refused before anything changes. | unit |
| V1-BACK-13 | Checking a backup, restoring one and moving the backups to another place can take many minutes: the answer keeps its connection alive meanwhile, so no browser or proxy gives up on work that goes on. | unit |

## DOC: documentation and errors

| ID | Requirement | Verified by |
|---|---|---|
| V1-DOC-01 | Every v1 step appears in the generated manual guide (decision 73), checked against a golden file. | unit |
| V1-DOC-02 | Every failure a user can see has a catalogue code; no free-text error reaches the UI. | unit |

## Out of scope for v1

- WordPress and stores, Resend, Cloudflare automation, add-on handoffs (v2, decision 43).
- Updating components after install, and the update policy (later).
- The hosted control plane, installer gating and entitlement, telemetry transmission.
- A hosted public reachability checker (decision 89, moved to v2).

## Environments for this work (decision 79)

- **GitHub's own machines** run CI, including every e2e test with its own throwaway instances (decision 218; ci01
  did until 2026-12-22).
- **A new lab VM, `ahi-lab01`** (decision 85), for trying full installs by hand through the UI. Nothing else
  runs there.
- **A separate clone of `artisan-hub`** for the hub changes, landing by pull request.
- Nothing existing is touched: not the production hub or its host, not the existing Authentik, Spoolman
  or proxy, not DNS, and not the workloads on the general Docker host.

## Questions answered at confirmation

Answered on 2026-11-09 and recorded as decisions in the decision log.

1. Authentik is required in v1 (decision 80).
2. Hub images go to GitHub Container Registry from the hub repository's own CI on GitHub-hosted runners
   (decision 81). Apple builds for the phone and desktop apps run on a self-hosted runner on the Mac mini
   (decision 82); that is outside the installer.
3. Preflight thresholds as recommended (decision 83).
4. Hub changes are made in a separate clone and opened as pull requests; nothing is deployed to the
   production hub (decision 84).
5. A new lab VM, `ahi-lab01` (decision 85).
6. The managed proxy is NPMplus, matching the owner's environment (decision 86).
7. LAN-only TLS uses a certificate authority the installer creates per install, loaded into NPMplus
   (decision 87). The recommendation was Caddy's own authority; it changed with the proxy.
8. Backups run nightly to a host folder, keeping 7 daily and 4 weekly, and the folder can be changed after
   install (decision 88, V1-BACK-07).
9. The hosted reachability checker moves to v2; v1 ships the offline fallback (decision 89).
