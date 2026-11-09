# v0 implementation notes

Choices made while building v0 that are not product decisions, recorded so they are not rediscovered.
Product decisions belong in the decision log in `artisan-hub-master`.

## Stack and versions

- Python 3.12, FastAPI 0.162, Pydantic 2.14, uvicorn 0.54. Pins are exact, as in the hub.
- SvelteKit stays on the 2.x line the hub uses (2.70, Svelte 5, Vite 8), although 3.x exists, so the two
  share a toolchain. Moving both to 3.x is a separate, deliberate change.
- Nuitka 4.3.5 for the compiled build.

## Shape of the code

- The package is `manager`. The plan is a frozen Pydantic model serialised as sorted JSON, so golden files
  are stable and diffs are readable.
- The error catalogue is TOML, read with the standard library. `tests/golden/error_codes.txt` is the
  append-only list of every code ever issued.
- Containers carry a hash of their spec as a label. Apply compares hashes, so a changed spec replaces the
  container and an unchanged one is left alone; that is what makes apply idempotent and resumable.
- Apply never removes volumes. Only an explicit teardown with data does.
- v0 has no production components. The apply engine takes a component catalogue from the caller, and the
  tests supply a demo stack (nginx and redis) for the two-container and flagship tests.
- Step modules are listed by name in `STEP_MODULES` and imported at startup. That is deliberate: it is the
  case a compiled build gets wrong, and V0-BUILD-04 proves it does not.
- uvicorn is started with its loop, protocol and websocket choices named explicitly, because it otherwise
  imports them by string at runtime.

## Backups

- A backup is a gzipped tar: `manifest.json`, `plan.json`, `secrets.enc`, and `data/config/...`.
- Secrets are encrypted with Fernet, keyed by scrypt (n = 2^15) from the install passphrase, with a fresh
  salt per backup recorded in the manifest.
- Reading a backup verifies everything, including the passphrase, before restore touches the host.

## CI

- One job with ordered stages, so the reports from every stage feed one traceability report.
- Every stage runs in containers. The runner needs only Docker, and the same scripts run by hand.
- Requirements proved by a CI step rather than a test (compose from a clean checkout, the compiled image
  building, the unit suite running without network) are recorded by that step in the same result format.
- Cleanup runs always, removes only labelled resources and this run's own names, and hands the workspace
  back to the runner user, because containers write into it as root.

## Open items touching v0 code

- Product naming: one constant each in `manager/config.py` and `frontend/src/lib/product.js`.
- Installer gating and entitlement: `manager/entitlement.py` is the hook, called at startup, a no-op for now.

## Found while building, for later

- The registry endpoint lists routes from the app's OpenAPI schema. FastAPI now wraps included routers in
  private objects, so walking `app.routes` is not stable across versions.
- The compiled executable is `artisanhub-manager`, not `manager`: Nuitka puts package data in a `manager/`
  folder in the distribution, and the two names collide.
- Starlette warns that its test client's use of httpx is deprecated in favour of `httpx2`. Tests still pass;
  move the test client over when FastAPI's own guidance settles.
- Nuitka's anti-bloat plugin leaves out the `_json` and `_bisect` accelerators, so the compiled manager uses
  the pure Python fallbacks. Harmless at v0 scale; revisit if JSON handling ever shows up in profiles.
