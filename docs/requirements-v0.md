# OpenPrintHQ installer: v0 requirements

Status: **Confirmed 2026-11-09** by merging pull request #1. IDs are stable: a requirement may be
reworded or withdrawn, never renumbered, and a withdrawn ID is never reused.

Sources: `docs/installer-v0-kickoff.md` and `docs/installer-decision-log.md` in `artisan-hub-master`.
Decision numbers are given where a requirement implements one.

## How to read this

- Each requirement has an ID of the form `V0-<AREA>-<NN>`, where AREA is uppercase letters only and NN
  is two digits, a statement, and how it is verified.
- Tests reference IDs. Pytest uses `@pytest.mark.req("V0-DRV-01")`. Playwright puts the ID in the test
  title as a tag, for example `@V0-SCAF-02`.
- The traceability report (V0-TRACE) parses this file for IDs. A requirement is covered when at least
  one passing test references it.
- Verification kinds: **unit** (pytest, fake driver, no Docker, no network), **e2e-docker** (pytest
  against real Docker), **ui** (Playwright), **build** (CI job against the compiled image), **ci** (the
  pipeline configuration itself).
- Items marked as accepted additions are not in the kickoff deliverables. They were accepted at
  confirmation (decision 76).

## SCAF: repository scaffold (deliverable 1)

| ID | Requirement | Verified by |
|---|---|---|
| V0-SCAF-01 | The backend is a FastAPI app exposing `GET /health`, returning 200 with the service name, version and build kind (`source` or `compiled`). | unit |
| V0-SCAF-02 | The frontend is a SvelteKit app matching the hub (SvelteKit 3, Svelte 5, static adapter) with one placeholder page that calls `/health` and shows the result. | ui |
| V0-SCAF-03 | `docker compose up` in a clean checkout starts backend and frontend in development mode with no manual steps, no environment file to edit, and no host prerequisites beyond Docker and compose v2. | ci: a job runs it from a clean checkout and waits for health |
| V0-SCAF-04 | Python is linted and formatted with ruff. The frontend is checked with svelte-check and formatted with prettier. A violation fails CI. Dependencies are pinned, as in the hub. | ci |
| V0-SCAF-05 | One CI pipeline runs on every pull request and on `main`: lint, unit, ui, e2e-docker, compiled build, traceability report. Jobs run on GitHub's own machines (decision 218), side by side, with e2e-docker in shards (decision 205). A change touching only documentation skips the ui and e2e-docker jobs, one touching only the frontend skips e2e-docker, and a push to `main` whose code a pull request's passing run already proved skips both; the traceability report then requires only what ran. A nightly run on `main` runs every stage. | ci |
| V0-SCAF-06 | Accepted addition (decision 76). Secret scanning as a pre-commit hook and a CI job from the first commit. The repo is private, but closed code still must not carry credentials, and the same discipline is already required for the public repos. | ci |
| V0-SCAF-07 | Accepted addition (decision 76). A CI check fails on an em dash in any Markdown file or script, so the documents rule is enforced rather than remembered. | ci |
| V0-SCAF-08 | Every CI job runs on GitHub's own machines, `runs-on: ubuntu-latest`, and none on a self-hosted runner, since the repository is public (decision 218). Every job that creates Docker resources labels them and removes them, acting only on labelled resources (V0-DRV-05), so jobs never touch anything else on the runner. No workflow uses `pull_request_target`. | ci |

## CON: constraints carried from the invariants

| ID | Requirement | Verified by |
|---|---|---|
| V0-CON-01 | The manager listens on port 18367 by default (decision 74). The bind address is configurable; nothing in the repo routes it through a public reverse proxy. | unit |
| V0-CON-02 | Only the manager service mounts the Docker socket. A test parses every compose file in the repo and fails if any other service mounts it (invariant 5). | unit |
| V0-CON-03 | Every container the apply engine creates gets a Docker restart policy of `unless-stopped`. No systemd units are written (decision 6). | unit |
| V0-CON-04 | The manager image contains only first-party code and its language dependencies. Third-party services, including those in the test stacks, are pulled at run time, never baked in (decision 8). | build: image inventory checked against an allowlist |

## DRV: Docker driver interface (deliverable 2, decision 44)

| ID | Requirement | Verified by |
|---|---|---|
| V0-DRV-01 | One driver interface covers: image pull; container create, start, stop, remove, inspect, list, logs; volume create, list, remove; network create, list, remove, connect. The apply engine depends on the interface only. | unit |
| V0-DRV-02 | A fake driver implements the interface in memory. It records every call in order, returns scripted state, and can be told to fail a named call with a named error, so failed and interrupted applies can be tested. | unit |
| V0-DRV-03 | A real driver implements the interface against the Docker Engine API over the socket. One contract test suite runs against both drivers, so the fake cannot drift from real behaviour. | unit (fake), e2e-docker (real) |
| V0-DRV-04 | The real driver module is the only code that imports the Docker client or opens the socket. A test fails on any other import. | unit |
| V0-DRV-05 | Everything the driver creates carries an `artisanhub.managed` label and an install ID label. Listing, cleanup and teardown act on labelled resources only, so neither the installer nor its tests ever touch containers they did not create. | unit, e2e-docker |

## PLAN: the plan document and apply engine (deliverable 3, decisions 3, 4, 8, 36)

| ID | Requirement | Verified by |
|---|---|---|
| V0-PLAN-01 | The plan is a Pydantic model serialised as one document: schema version, farm, per-component mode, hostnames, optional features, and per-step verification records (step ID, status, timestamp, error code). | unit |
| V0-PLAN-02 | Farm is required and is `openprinthq` (OpenPrintHQ Farm), the only farm since hub sha-8737ff4. A plan with none, a list, or any other value, `legacy_farm` included, fails validation (invariant 1, decision 8). | unit |
| V0-PLAN-03 | Each component's mode is exactly one of `connect`, `managed` (pulled and owned by the installer) or `skip` (decision 4). | unit |
| V0-PLAN-04 | The plan never contains secrets. Secret values live in a separate store and the plan holds references only (decision 36). A test serialises a fully populated plan and fails if any secret value appears in it. | unit |
| V0-PLAN-05 | The schema is versioned with forward migrations. v0 ships schema version 1 and a migration from a fixture version 0, so the migration path is exercised from the start. Loading a plan newer than the code understands fails with a catalogue error. | unit |
| V0-PLAN-06 | Golden files: a set of interview answers produces an exact expected plan. | unit |
| V0-PLAN-07 | Golden files: a plan produces an exact expected sequence of driver operations from the apply engine, as recorded by the fake driver. | unit |
| V0-PLAN-08 | Apply is idempotent: applying the same plan a second time performs no changes. | unit |
| V0-PLAN-09 | Apply is resumable: if apply fails partway (fake driver failure injection), applying again completes it without repeating finished work or leaving duplicates. | unit |

## STEP: the step type (deliverable 4, decisions 18, 20)

| ID | Requirement | Verified by |
|---|---|---|
| V0-STEP-01 | One step type with five parts: explain (plain-language text), act (optional deep link and optional download), collect (typed field definitions), verify (a callable that makes a real check and returns pass or a catalogue error code), record (writes the result into the plan). | unit |
| V0-STEP-02 | Steps register by decorator into a registry keyed by a stable step ID. Duplicate IDs fail at startup. | unit |
| V0-STEP-03 | A step can be deferred. An install completes with deferred steps recorded as pending in the plan, and a deferred step can be resumed later. | unit |
| V0-STEP-04 | Two or three example steps prove the shape: one purely local check, and one with a deep link and a collected field verified against a recorded HTTP fixture (decision 46). | unit |
| V0-STEP-05 | Accepted addition (decision 76). A generator renders the registered steps to Markdown manual documentation: explanation, link, fields and how each is verified. Decision 73 makes that documentation load-bearing, so v0 proves the step type carries enough to generate it. | unit (golden file) |

## ERR: error catalogue (deliverable 5)

| ID | Requirement | Verified by |
|---|---|---|
| V0-ERR-01 | The catalogue is a data file, not strings in code. Each entry has a stable code, a plain-language message and a "what to check" list. It is loaded and validated at startup; duplicate codes or missing fields fail. | unit |
| V0-ERR-02 | Codes are stable. A committed snapshot of the code list fails CI if a code is removed or renamed. Codes can only be added or marked retired. | unit |
| V0-ERR-03 | Every error code referenced in source and in step definitions exists in the catalogue. | unit |
| V0-ERR-04 | Each entry declares whether it may be included in telemetry, so the later telemetry work reads from the same file (working rule: one error catalogue). Nothing is sent in v0. | unit |

## TRACE: requirement traceability (deliverable 6, decision 41)

| ID | Requirement | Verified by |
|---|---|---|
| V0-TRACE-01 | This file is the requirement source and its table format is the contract. A registered pytest marker `req` takes one or more IDs, and an ID not found in this file fails the run. | unit |
| V0-TRACE-02 | Playwright tests carry IDs as title tags and are included in the report. | ui |
| V0-TRACE-03 | A report script lists every requirement with the passing tests that reference it, and lists the uncovered ones. CI publishes the report as an artifact. For the v0 release, every requirement not withdrawn must be covered. | ci |

## TEST: test suites (deliverable 7)

| ID | Requirement | Verified by |
|---|---|---|
| V0-TEST-01 | Pytest runs from the first commit. The unit suite needs neither Docker nor network access. | ci |
| V0-TEST-02 | Playwright runs in CI against the running development frontend. | ci |
| V0-TEST-03 | An e2e-docker test brings up a trivial two-container stack (a web container and a dependency, on a shared network, with a volume) through the real driver, asserts it serves, tears it down, and asserts that no labelled container, volume or network remains. | e2e-docker |

## FLAG: the flagship end to end test (deliverable 8, decisions 36 to 38, 48)

| ID | Requirement | Verified by |
|---|---|---|
| V0-FLAG-01 | A backup keeps three layers separate: the plan, the secrets encrypted with a passphrase set at install, and the data. v0 implements the config-only data tier (decision 37). | unit |
| V0-FLAG-02 | Restoring with the wrong passphrase fails with a catalogue error and changes nothing. | unit |
| V0-FLAG-03 | Install, back up, destroy, restore onto a different hostname, against the fake driver. Restore asks what changed; a new hostname rewrites every hostname in the plan and marks the affected verification steps for re-run. The test asserts the restored stack matches the original apart from the hostname. | unit |
| V0-FLAG-04 | The same flow against real Docker with the trivial two-container stack, asserting the stack serves on the new hostname after restore. | e2e-docker |

## BUILD: Nuitka spike (deliverable 9, round 5)

| ID | Requirement | Verified by |
|---|---|---|
| V0-BUILD-01 | A multi-stage Dockerfile compiles the backend with Nuitka and produces a runnable image, with build caching in CI. | build |
| V0-BUILD-02 | The compiled image answers `/health` with build kind `compiled`. | build |
| V0-BUILD-03 | Runtime annotations survive compilation: the compiled image's OpenAPI schema is identical to the source build's, and an endpoint with a typed request body rejects invalid input with 422. Verified by running the same API test suite against both builds. v0 has no database, so this covers FastAPI and Pydantic (decision 78). | build |
| V0-BUILD-04 | Decorator-registered modules are force-included: the compiled image's routers and step registry match the source build's exactly. | build |

## Recorded TBDs

These are not requirements. Where they touch v0 code they are marked TBD rather than decided.

- **Installer gating and entitlement** (decision 73). Settled for the general release: the installer is free
  (decision 255). The manager's startup has a marked hook where a check would go.
- **Product naming** for the installer and manager UI. v0 uses the working name "OpenPrintHQ installer"
  from a single config constant.
- **App entitlement, managed WordPress openness, public issues.** No v0 code touches these.

## Deferred, not v0

- Retaining symbols for compiled tracebacks (decision 52 caveat). The spike proves the build; support
  tooling waits for v1.
- Telemetry transmission, the diagnostic bundle, the interview UI and every component (v1 and v2 scope).

## Resolved at confirmation

1. The three proposed additions are accepted: V0-SCAF-06, V0-SCAF-07, V0-STEP-05 (decision 76).
2. CI runs on a self-hosted runner in the homelab, `ci01`, added as V0-SCAF-08 (decision 77). Replaced by
   decision 218 once the repository was public.
3. No database in v0; the annotation check covers FastAPI and Pydantic (decision 78).

## Questions for confirmation (history)

1. Accept or drop each Proposed item: V0-SCAF-06, V0-SCAF-07, V0-STEP-05.
2. CI runner. GitHub-hosted runners have Docker, but minutes are billed on private repos and Nuitka
   builds are slow. A self-hosted runner on the homelab avoids that, at the cost of keeping it secure
   and patched.
3. SQLAlchemy. The kickoff names it for the annotation check, but the plan is a document and v0 needs no
   database. Proposed: no database in v0, and V0-BUILD-03 covers FastAPI and Pydantic only. If the
   installer will use SQLAlchemy later, the spike should cover it now.
