# openprinthq-installer

The OpenPrintHQ installer and control plane. **Free to use, source-available, not open source.** It is free for your
own hub, or to help a friend with theirs, and it needs no license key and no account with us. Paid setup and hosting
for others aren't included: only the owner of OpenPrintHQ may use the installer for payment, or as part of any service
for others. Section 2 of [its agreement](backend/manager/legal/installer-license.md) has the terms. The hub and the farm
have their own open-source license, so anyone may still install and host those by hand
([how](https://github.com/norjms/openprinthq/blob/main/docs/install-by-hand.md)).

The code is public to read (since 2026-12-07) but carries no open-source licence. A few files in it do have one, because
of where they come from: the farm's printer catalog (AGPL-3.0) and the files that run inside WordPress (GPL-2.0 or
later). They are listed in [third-party-notices.md](backend/manager/legal/third-party-notices.md), and the installer's
own terms do not apply to them.

A mastercontainer that interviews the user, pulls and configures the stack, then stays running to
handle updates, backups and restores. It is the only part of an installation that holds the Docker
socket, and it listens on port 18367, on the host or LAN only, never behind a public proxy.

Read these in `norjms/openprinthq-master` before writing code:

- `PROJECT_INSTRUCTIONS.md`, authoritative. The architecture invariants are settled product decisions.
- `REPO_RULES.md`, git and publishing rules.
- `docs/installer-decision-log.md`, the numbered decisions with rationale, and the live open items.
- `docs/installer-v0-kickoff.md`, the v0 brief.

The hub is open source under AGPL-3.0 and must never depend on this repository to function. The
connection and setup API lives in the hub; this installer calls it from outside, never the reverse.

## Status

v2: the manager installs and runs a whole OpenPrintHQ installation, through its own screens or the install
API: the hub and its database, signing in (Authelia with LLDAP), the proxy and its certificates, the farm,
Spoolman, the store, the desktop apps, backups and restores, and updates. The requirement lists are
[docs/requirements-v0.md](docs/requirements-v0.md), [docs/requirements-v1.md](docs/requirements-v1.md) and
[docs/requirements-v2.md](docs/requirements-v2.md); every test names the requirement IDs it proves, and CI
publishes a traceability report. Implementation choices are in
[docs/v0-implementation-notes.md](docs/v0-implementation-notes.md) and
[docs/v1-implementation-notes.md](docs/v1-implementation-notes.md).

How to start and sign in to the manager: [docs/running-the-manager.md](docs/running-the-manager.md). The install
API: [docs/install-api.md](docs/install-api.md). Release trains and how an update is installed and undone:
[docs/release-trains.md](docs/release-trains.md). A second machine that can take over:
[docs/standby-server.md](docs/standby-server.md). Taking it off a machine again:
[docs/removing.md](docs/removing.md). Names that keep the product's old name:
[docs/legacy-names.md](docs/legacy-names.md).

## Layout

| Path | What |
|---|---|
| `backend/manager/` | The manager: FastAPI app, plan, apply engine, Docker driver, steps, errors, backup |
| `backend/tests/` | Unit tests (fake driver), e2e tests (real Docker), build tests (compiled image) |
| `frontend/` | SvelteKit UI: the installer's screens, and their Playwright tests |
| `tools/` | Traceability report, its pytest plugin, the em dash check, the hub contract checks (`hub_contract/`) |
| `scripts/ci/` | One script per CI stage; each runs the same on the runner or by hand |
| `compose.yaml` | Development environment |

## Development

The only host requirement is Docker with compose v2.

```sh
docker compose up            # manager API on 127.0.0.1:18367, UI dev server on 127.0.0.1:5173
scripts/ci/unit.sh           # unit tests: no Docker socket, no network
scripts/ci/e2e.sh            # against real Docker; creates and removes labelled containers
scripts/ci/hub.sh            # the hub's side of the contract, inside the pinned hub image
scripts/ci/lint.sh           # ruff, svelte-check, prettier, em dash check
scripts/ci/build.sh          # Nuitka compiled image, compared with the source build
scripts/ci/trace.sh          # traceability report from reports/
scripts/ci/precheck.sh       # before a push: lint, unit, and the e2e modules and screens a change touches
pre-commit install           # secret scan, ruff and the em dash check before each commit
```

In development the screens come from the Vite dev server on 5173, which proxies `/api` and `/health` to
the manager. The release images build the screens in and serve them from the manager's own port, 18367
(`AHI_UI_DIR`). `scripts/ci/build.sh` builds both images with the frontend as the named build context `ui`.

The manager needs its own sign-in (V1-MGR-06). In development, each start with no browser signed in prints a one-time link in
`docker compose logs manager`; open it on port 5173 instead of 18367. For a new one, run
`docker compose exec manager python -m manager signin-link`. See `docs/running-the-manager.md`.

Tests mark the requirements they prove with `@pytest.mark.req("V0-DRV-01")`; Playwright tests put
`@V0-...` tags in their titles. An ID that is not in the requirement list fails the run.

Golden files live in `backend/tests/golden/`. After an intended change, regenerate with
`AHI_UPDATE_GOLDEN=1` and review the diff before committing.

### The user guide

**Every change works out what the user guide needs, in the same work.** The guide's chapters are `docs/guide*.md` in
[openprinthq](https://github.com/norjms/openprinthq), shown under Help in the hub and at
[openprinthq.com/guide](https://openprinthq.com/guide/). When people can see a change (a page, a button, a word on screen, a step in installing or updating), update the chapter about installing, updating or settings
and its picture there with a pull request of its own, and link it under "User guide" in this one. When the guide needs
nothing, say why there.

## CI

Every pull request and every push to `main` runs on GitHub's own machines (decision 218): lint, secret
scan over the full history, unit tests, the dev environment with Playwright, e2e tests against real
Docker, the hub contract checks inside the pinned hub image, the compiled build, and the traceability
report, which fails if any requirement lacks a passing test.

The jobs run side by side, each on its own machine (decision 205): lint, secrets and unit; the UI; the e2e
tests in three shards (`AHI_E2E_SHARD`, balanced by `backend/tests/e2e-weights.json`, which a unit test
keeps to the e2e modules); the hub contract and build; then the report. Each job has its own tag
(`AHI_JOB`) in its run ID, so its names and its clean-up never meet another job's, and test installs let
Docker pick their host ports. `tools/ci_scope.py` skips the UI and e2e jobs for a change to documentation
only, e2e for one to the frontend only, and both for a push to `main` whose code a pull request's passing
run already proved; the report then requires only what ran, and a nightly run on `main` runs everything.
