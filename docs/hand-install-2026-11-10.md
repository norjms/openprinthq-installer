# Hand install on the lab VM, 2026-11-10

Decision 85: a full install by hand through the screens on `ahi-lab01`, then backups, then a restore onto
new names, recording what was confusing or broken and fixing each with a test.

## How it was run

- The compiled manager image, built from this branch, started with the documented `docker run` and
  nothing else. The screens were used through a browser at 1920 x 1080, step by step, with a screenshot
  and the screen's text checked at each step.
- A managed stack: database, Authentik, proxy and Spoolman all "Install it for me". OpenPrintHQ as the
  farm, workspace "Artisan Lab". A hub used only at home, at `hub.ahilab.lan`.
- The browser was pointed at the lab VM for those names, standing in for a router DNS entry. Nothing
  outside the lab VM was changed.
- The hub's image is private on GitHub Container Registry today, so it was copied to the lab VM the way
  an earlier pull would have left it. Every other image was pulled from its public registry.
- After the install: the owner chose akadmin's password, signed in to the hub, set up backups and backed
  up. Then the installation, the manager and its data volume were removed, leaving only the backup
  folder, and a fresh manager restored the backup onto `hub2.ahilab.lan` and `auth2.ahilab.lan`. The
  owner signed in there with the same password, and the summary read "Nothing. Everything is checked."

## Findings

| # | What happened | Fix | Test |
|---|---|---|---|
| F1 | Pulling the hub's image failed with "unauthorized": the `artisan-hub` package is private. A real user's install would stop there. | None in the installer. Decision 81 publishes hub images openly; until the package is public, an install outside the owner's account cannot pull it. | Owner's call. |
| F2 | The check screen promised a memory check that does not exist. | The description lists the real checks. | Playwright |
| F3 | Checks were listed in id order. | A fixed order in the API: Docker Engine, Compose, processor, disk, port 80, port 443. | unit |
| F4 | A passed check showed only "Passed". | Each check shows what was found and what is needed, from the API. | unit, Playwright |
| F5 | The farm cards gave no hint what either farm is, or that the installer does not install it. | One line each, from the API. | unit, Playwright |
| F6 | "Workspace name" had no hint. | It says it is the name of the hub's first team. | Playwright |
| F7, F14 | Nothing told a home-only user that their devices must find the hub's and Authentik's names at this machine. A real user would get "server not found". | A hint on "How the hub is reached", and a "Make the names reach this machine" panel on the summary with the names, this machine's address, router and hosts-file instructions and a copy button. | unit, Playwright |
| F8 | No sign which component choice is the easy one. | "Recommended" on "Install it for me". | Playwright |
| F9 | Each component's name was in the page twice. | Once, keeping the fieldset and legend. | Playwright |
| F10 | Suspected: Spoolman's skip warning missing. | It was shown when "Skip it" is chosen; now tested. | Playwright |
| F11 | Install started with no review of the choices. | "What will be installed" before the Install button, from the API state. | Playwright |
| F12 | Authentik's name showed `auth.example.org` as its placeholder, not the real default. | The real default, and that leaving it empty uses it. | unit, Playwright |
| F13 | The certificate trust list showed raw keys ("macos", "ios"). | Proper names. | Playwright |
| F15, F17 | The owner could never sign in. With Authentik 2026.8, the bootstrap token that gives the installer its API token also closes Authentik's initial setup, so akadmin had no password and no way to get one. The summary pointed at the closed page. CI signed in as a separate test person, so it never saw this. | Decision 107: a one-time link from Authentik's own recovery flow, from a button on the sign-in step. The owner chooses the password on Authentik's page; the installer never sees it. | unit, e2e (the owner's own route), Playwright |
| F16 | "2 step(s) left". | "2 steps left", "1 step left". | Playwright |
| F18 | The hub's worker was reported unhealthy for good while the installer said all was done: it inherited the hub image's web health check. | The worker runs without it, as in the hub's own compose file. | unit, e2e: no container of a finished install is unhealthy |
| F19 | After upgrading the manager the documented way (remove the container, run the new image), it was off the stack network and could not reach Authentik or the hub. A plain restart keeps networks, so the restart tests never saw it. | Decision 108: the manager joins its installation's network again as it starts. Upgrading is documented. | unit, build stage: the real container is replaced and must reach Authentik |
| F21 | Suspected: the backups card did not refresh after "Back up now". | Not reproduced on a second, closer look: the card shows "A backup is running", then the new backup. | None needed. |
| F22 | The restore screen showed the backup's date as a raw ISO timestamp. | A readable local date. | Playwright |
| F23 | The restore form asked for Authentik's name before the hub's. | The hub's name first. | Playwright |
| F24 | After the restore, "Sign in to the hub" read as on a first install, though the password and the owner were restored. | A note while the step waits to be checked again: sign in once at the new name with the same account. | unit, Playwright |

## Worked as designed

- Preflight, the install itself (12 phases in about six minutes, most of it downloads), the certificate
  authority constrained to `ahilab.lan`, and its download.
- Backups: the first at setup, encrypted, 7.3 MB, retention keeping the newest of the day.
- The restore: the backup checked before anything changed, the install ID kept, the new names written
  through, the same authority kept because the new names are inside its constraint, and the hub's data,
  owner and Authentik's password all back.

## Left for the owner

- F1, the hub image's visibility.
- Anyone who can reach the manager's port can now ask for a one-time admin link to the Authentik it runs.
  The manager already holds the Docker socket and has no sign-in of its own (decisions 2 and 74), so this
  adds no new kind of access, but it is now one click.
- The hub shows akadmin as "authentik Default Admin", Authentik's own name for it.
