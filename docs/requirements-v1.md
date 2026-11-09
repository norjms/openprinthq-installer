# ArtisanHub installer: v1 requirements

Status: **DRAFT, awaiting owner confirmation.** Nothing is built against these IDs until this is confirmed
by merging the pull request that adds it. After that, IDs are stable: a requirement may be reworded or
withdrawn, never renumbered, and a withdrawn ID is never reused.

Scope (decision 42): preflight, farm choice, the hub and its database, Spoolman, reverse proxy and TLS,
Authentik, and backup and restore. v0's requirements stay in force; v1 builds on them.

Sources: `docs/installer-decision-log.md` and `PROJECT_INSTRUCTIONS.md` in `artisan-hub-master`. Decision
numbers are given where a requirement implements one. Where a requirement rests on an open question, the
question number is given and the requirement is written with the recommended answer; the questions are at
the end.

## How to read this

The same conventions as v0: IDs of the form `V1-<AREA>-<NN>` (AREA is upper case letters only), tests
reference them with `@pytest.mark.req` or a Playwright `@V1-...` tag, and the traceability report covers
both lists. Verification kinds are as in v0, plus **hub** (tests in the `artisan-hub` repository, run by
its own CI, recorded into this report from the hub's results).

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

## UI: interview screens

| ID | Requirement | Verified by |
|---|---|---|
| V1-UI-01 | The interview runs in order: preflight, farm choice, whether the hub is used away from home, the three-way question for each component, the guide-and-verify steps, apply, summary. | ui |
| V1-UI-02 | Every guide-and-verify step shows its explanation, deep link, any download, its fields and a verify button. A failure shows the catalogue message and what to check, never a raw error. | ui |
| V1-UI-03 | Deferred and failed deferrable steps are listed as pending on the summary and can be resumed from there. | ui |
| V1-UI-04 | Every screen is keyboard operable with labelled fields, and an automated accessibility check reports no serious or critical violations. | ui |

## PRE: preflight (decision 7)

| ID | Requirement | Verified by |
|---|---|---|
| V1-PRE-01 | Preflight runs before any question and checks: Docker Engine version, compose v2 version, CPU architecture, free disk where Docker keeps its data, whether ports 80 and 443 are free, and whether a printer address the user gives is reachable from the host. | unit, e2e-docker |
| V1-PRE-02 | Thresholds (question 3): Docker 24.0 or newer, compose 2.20 or newer, amd64, at least 20 GB free to install and 50 GB recommended. Below a floor blocks with a catalogue error; below a recommendation warns. | unit |
| V1-PRE-03 | Each check's result and catalogue code is recorded in the plan, shown with what to check, and can be run again. | unit |

## FARM: farm choice (decisions 8 to 10, invariant 1)

| ID | Requirement | Verified by |
|---|---|---|
| V1-FARM-01 | The farm screen asks for exactly one farm, says the choice is effectively permanent once files, jobs or spools exist, and says only OpenPrintHQ can ever move to hosting. | ui |
| V1-FARM-02 | The installer sets the farm in the hub through the hub's setup API (V1-HUB-03). The hub never infers it (V1-HUB-02). | e2e-docker |
| V1-FARM-03 | Once the hub holds files, jobs or spools, changing the farm is refused with a catalogue error. | unit, e2e-docker |

## HUB: changes in the open hub (invariants 3 and 4)

Made in `artisan-hub` by pull request from a separate clone (decision 79), and tested there. The installer's
e2e suite then tests the same behaviour from outside, against the published image.

| ID | Requirement | Verified by |
|---|---|---|
| V1-HUB-01 | The hub's web and worker ship as one versioned image in a registry (question 2), built by the hub's own CI and pulled by digest. | hub, e2e-docker |
| V1-HUB-02 | The farm is an installation-level setting, set explicitly, replacing the inference. Connecting the other farm is refused. On upgrade, an existing installation's current effective farm is written as its explicit setting, so nothing changes for it. | hub |
| V1-HUB-03 | A setup API under `/api/setup/v1`, with a stability guarantee, authenticated by a one-time setup token given to the hub at start: create the first team, set the farm, and mint a scoped API key for the installer. It refuses once setup is complete. The hub's own first-run page uses the same API, so the hub is complete without the installer. | hub, e2e-docker |
| V1-HUB-04 | No hub setting defaults to an address of the current deployment. A fresh hub given only a database, its secrets and its public URL starts cleanly; anything unset is simply not connected. | hub |
| V1-HUB-05 | The hub's health endpoint reports database readiness and whether schema migrations have finished, so apply can wait on it. | hub, e2e-docker |

## DB: the hub's database (decision 12)

| ID | Requirement | Verified by |
|---|---|---|
| V1-DB-01 | Managed: the installer pulls a pinned Postgres, owns its volume, generates its password into the secret store, and never publishes it outside the stack network. | e2e-docker |
| V1-DB-02 | Adopt an existing Postgres: a privileged credential is used once to create the database, user and password, verified by writing and reading a table, then discarded. It is never stored and never backed up. | e2e-docker |
| V1-DB-03 | Manual fallback: a guide step for creating the database and user by hand, verified the same way. | unit |

## SPOOL: Spoolman

| ID | Requirement | Verified by |
|---|---|---|
| V1-SPOOL-01 | Managed: a pinned Spoolman image with its own volume. | e2e-docker |
| V1-SPOOL-02 | Connect an existing Spoolman: the address is verified with a real API call. | e2e-docker |
| V1-SPOOL-03 | Skip: the installer says what the hub loses without it. | unit |
| V1-SPOOL-04 | The chosen Spoolman is registered in the hub through the hub's connection API, and the hub's own connection test passes. | e2e-docker |

## PROXY: reverse proxy and TLS (decisions 13 and 16, invariant 9)

| ID | Requirement | Verified by |
|---|---|---|
| V1-PROXY-01 | The interview asks whether the hub will be used away from home. No: the hub stays LAN only and the public DNS and public TLS steps disappear. Yes: a public hostname is required. | unit |
| V1-PROXY-02 | Adopt an existing proxy: collect the external hostname and generate the configuration for Caddy, nginx and Traefik, plus written steps for Nginx Proxy Manager. Verified by a request through that hostname reaching the hub with a one-time token. | unit (golden), e2e-docker |
| V1-PROXY-03 | Managed proxy (question 6): the installer pulls Caddy and routes the hub's hostname to the hub. The manager is never routed through it. | e2e-docker |
| V1-PROXY-04 | Public TLS: certificates by ACME through the managed proxy. Tests use a throwaway ACME test server, never a real certificate authority. | e2e-docker |
| V1-PROXY-05 | LAN-only TLS (question 7): the proxy's own certificate authority, with the root certificate offered for download and trust instructions for each operating system. | unit, e2e-docker |
| V1-PROXY-06 | Model uploads to the hub's own hostname are not limited by the proxy below the hub's own limit. Generated configuration sets it, and a 150 MB upload succeeds through the proxy. | unit (golden), e2e-docker |
| V1-PROXY-07 | Reachability without a hosted checker (question 9): a one-line command to run from outside the network, carrying a one-time token; the hub echoing it back marks the step verified. Declaring the hub LAN only skips it. | unit |

## AUTH: Authentik (decision 11)

| ID | Requirement | Verified by |
|---|---|---|
| V1-AUTH-01 | Adopt an existing Authentik with one scoped API token: create the OIDC provider, the application and the user and admin groups, with the hub's callback as redirect URI. Running it again changes nothing. | e2e-docker |
| V1-AUTH-02 | Verified by a real sign-in: a test person signs in to the hub through Authentik and the hub reports the session and the right team role. | e2e-docker |
| V1-AUTH-03 | Blueprint fallback for anyone who will not give a token: a generated Authentik blueprint, verified by the same sign-in. | e2e-docker |
| V1-AUTH-04 | Managed: the installer pulls Authentik with its own database, sets the first admin at start, then configures it as in V1-AUTH-01. | e2e-docker |
| V1-AUTH-05 | Authentik cannot be skipped while the hub signs in only through OIDC (question 1). | unit |

## BACK: backup and restore (decisions 36 to 38)

| ID | Requirement | Verified by |
|---|---|---|
| V1-BACK-01 | The databases tier: the hub's Postgres dumped from a throwaway container on the stack network, plus Spoolman's data and Authentik's database when they are managed. | e2e-docker |
| V1-BACK-02 | The full tier adds the hub's data volume. The model library is left out unless chosen (decision 37). | e2e-docker |
| V1-BACK-03 | Scheduled backups to a host folder chosen at install, with retention (question 8). Failures appear in the UI with a catalogue code. | unit, e2e-docker |
| V1-BACK-04 | Restore asks what changed. A new hostname updates the hub's public URL, the proxy configuration and certificates, and Authentik's redirect URIs, and re-runs those verifications. | e2e-docker |
| V1-BACK-05 | The v1 flagship: install the full stack (managed Postgres, Spoolman, Caddy and Authentik), back up the full tier, destroy, restore onto a new hostname, and a person can sign in and see their data. | e2e-docker |
| V1-BACK-06 | Restore refuses to overwrite a running stack unless the user confirms in the UI, and says what will be replaced. | unit, ui |

## DOC: documentation and errors

| ID | Requirement | Verified by |
|---|---|---|
| V1-DOC-01 | Every v1 step appears in the generated manual guide (decision 73), checked against a golden file. | unit |
| V1-DOC-02 | Every failure a user can see has a catalogue code; no free-text error reaches the UI. | unit |

## Out of scope for v1

- WordPress and stores, Resend, Cloudflare automation, add-on handoffs (v2, decision 43).
- Updating components after install, and the update policy (later).
- The hosted control plane, installer gating and entitlement, telemetry transmission.
- A hosted public reachability checker (question 9).

## Environments for this work (decision 79)

- **ci01** runs CI, including every e2e test with its own throwaway instances.
- **A new lab VM** (question 5), for trying full installs by hand through the UI. Nothing else runs there.
- **A separate clone of `artisan-hub`** for the hub changes, landing by pull request.
- Nothing existing is touched: not the production hub or its host, not the existing Authentik, Spoolman
  or proxy, not DNS, and not the workloads on the general Docker host.

## Questions for confirmation

Each has a recommendation; the requirements above are written to it.

1. **Authentik required?** The hub signs in only through OIDC. Recommended: Authentik is required in v1
   (connect or managed, no skip). Local accounts in the hub would be a larger hub change for later.
2. **Where hub images come from.** Recommended: the hub repository's own CI publishes them to GitHub
   Container Registry, on GitHub-hosted runners (never ci01, because the hub repository goes public).
3. **Preflight thresholds.** Recommended: Docker 24.0, compose 2.20, amd64 only in v1, 20 GB to install,
   50 GB recommended.
4. **Hub changes by Claude.** Recommended: I make V1-HUB-01 to 05 in a separate clone of `artisan-hub` and
   open pull requests for you to merge. Nothing is deployed to the production hub; when and how to roll
   them out there is yours.
5. **A lab VM.** Recommended: a new VM, `ahi-lab01`, for trying installs by hand, built like ci01.
6. **Proxy to pull when there is none.** Recommended: Caddy, for its automatic certificates. Generated
   configuration also for nginx and Traefik, and written steps for Nginx Proxy Manager.
7. **TLS on a LAN-only hub.** Recommended: Caddy's own certificate authority, with the root certificate to
   download and trust, rather than plain HTTP.
8. **Backups.** Recommended: a host folder chosen at install, nightly, keeping 7 daily and 4 weekly.
9. **Public reachability checker (decision 17).** Recommended: v1 ships the offline fallback (V1-PROXY-07);
   the hosted echo service comes in v2 with Cloudflare.
