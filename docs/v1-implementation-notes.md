# v1 implementation notes

What building v1 settled that the requirements left open, and why. Product-level choices are also
recorded in the decision log in `artisan-hub-master`; the numbers are given.

## Slice 1: manager, preflight, farm, database, Spoolman

### The farm is fixed from the hub's setup on (decision 93)

V1-FARM-03 refuses a farm change "once the hub holds files, jobs or spools". The hub's setup API records
the farm once and has no way to change it, so in practice the farm is fixed from the moment the hub is set
up, which is stricter than the requirement and never weaker. Before apply the farm can be changed freely.
Since hub sha-8737ff4 OpenPrintHQ Farm is the only farm and the installer no longer asks; moving a hub from another farm is the hub's own farm move (its docs/farm.md).

### Preflight reads what a container can see

The manager runs in a container, so preflight works from what it can see from there:

- **Docker Engine version, processor type**: from the Docker API.
- **Compose version (decision 94)**: the host's command line tools are invisible from inside a container,
  so the documented start command passes `docker compose version --short` in as
  `AHI_HOST_COMPOSE_VERSION`. Without it the check warns rather than blocks.
- **Free disk**: measured on the manager's data volume. A named volume lives under Docker's data folder,
  so this is the disk Docker fills.
- **Ports 80 and 443**: a tiny pinned probe container briefly publishes each port. Docker refuses if
  anything on the host holds it, container or not. A busy port warns here; it only blocks once the user
  asks the installer to run the proxy (slice 2).
- **Printer**: a TCP connection from the manager to the address given, port 80 if none.

### The plan moves to schema 2

Adds the workspace name (the hub's first team, V1-HUB-03), and a warning code and detail on each
verification, for checks that pass below a recommendation. A version 1 plan migrates by changing only its
version number.

### Interview state is separate from the plan

The interview needs to hold partial answers, which a plan by design cannot (a connected component without
its address is not a valid plan). So `interview.json` holds the answers and every check and step result,
and the plan is built from it when apply starts, carrying those results as its verifications. After the
hub's setup, a retried apply reuses the plan it already had.

### Steps that must not keep a secret

`Field(keep=False)` marks a secret used only during verify. The privileged PostgreSQL login of V1-DB-02 is
the case: it creates the hub's own user and database and is then gone. The step stores only the hub's own
password, under `secret:database.password`, once it has been shown to work.

### PostgreSQL client

pg8000, which is pure Python, so the compiled manager needs no system library. Role statements take no
bind parameters, so the hub's generated password is written as a literal; it comes from
`secrets.token_urlsafe`, whose alphabet cannot break out of the quotes.

### Apply is a journal of phases

Secrets, images, network, database, Spoolman, hub, hub setup, connections. Each phase is recorded as it
starts and ends. On a rerun, finished phases are skipped; a phase cut off midway runs again, and each is
safe to repeat on its own. The hub's one-time setup is guarded twice: it is skipped once done, and the
hub's API key is saved before anything else happens after it. A changed plan starts a new journal. The
manager resumes an interrupted apply as soon as it starts.

### Removing a container removes its anonymous volumes

Images such as PostgreSQL declare a `VOLUME`. A container with nothing mounted there gets an unlabelled
anonymous volume, which used to outlive it. Removal now takes anonymous volumes with the container. Named
volumes, where the installer keeps data, are never touched by this.

### Which hub image

The hub image is pinned by digest, to a build of the public hub repository from GitHub Container Registry. The
package is public, so CI and installs pull it without signing in.

### Traceability while v1 is built

The report covers v0 and v1 together. `--require` gated on the requirements done so far, by ID or prefix,
alongside v0 in full, while the slices were built. With slice 3 and the hub's own requirements recorded
(below), `scripts/ci/trace.sh` runs with `--require-all`: every requirement not withdrawn needs a passing
test, and any failing test or unknown ID fails the report.

### The hub's own requirements (V1-HUB-02, V1-HUB-04)

Two hub requirements are not visible from outside a running install: that the farm is never inferred and
an upgrade turns the farm an installation already uses into its explicit setting (V1-HUB-02), and that no
hub setting defaults to a deployment's address (V1-HUB-04). The hub's tests prove them
(`backend/tests/test_setup_api.py` in artisan-hub), but the installer's CI never reads or clones the hub's
repository (V1-ENV-03), and the published image does not carry the hub's tests.

So the installer checks the image it pins. `scripts/ci/hub.sh` runs `tools/hub_contract/` with pytest
inside the pinned hub image (it ships pytest), with no network and the installer's trace plugin, and writes
`reports/trace-hub.json`. Each check starts the hub in a fresh interpreter with only a database, its
secrets and its public URL, as a restart would:

- a fresh hub starts, reports its database ready and migrations done, has no farm and no connections;
- before setup every farm connection is refused; after setup chooses a farm, the other farm is refused
  through the API and a farm connection written behind the API's back changes nothing;
- an older database with no installation row is upgraded: one farm in use becomes the explicit setting
  ("migrated"), teams that disagree keep their farms and nothing is guessed ("legacy");
- no setting default names a host other than this machine, a compose service or a public API.

These are the installer's own tests of the hub's behaviour, not copies of the hub's. When the hub pin
moves, they run against the new image with no other change. The hub's own suite still runs in its CI
before an image is published.

## Slice 2a: reverse proxy and TLS

### The proxy is a question, with no skip

The hub's public address is always HTTPS, so something has to terminate TLS: the managed NPMplus
(`need`) or the user's own proxy (`have`). There is no third answer. Choosing the managed proxy while
preflight found ports 80 or 443 busy is refused (`PROXY_PORTS_BUSY`), pointing at keeping the existing
proxy instead.

### NPMplus runs on the stack network, not the host network

NPMplus's own compose file uses the host network, which it needs only for CrowdSec. Here it runs on the
stack network with ports 80 and 443 published and nothing else, so it reaches the hub by name and its admin
interface on 81 is never on the host (V1-PROXY-03). The manager drives that interface over the stack
network. Sign-in sets a signed cookie rather than returning a token. The hub's public name is also an
alias of the proxy on the stack network, so inside the stack the name reaches the proxy without DNS. Apply
uses that to check the route by asking for the hub's health through it.

### Certificates

- **Away from home**: NPMplus obtains the certificate by ACME. `AHI_ACME_SERVER`,
  `AHI_ACME_SERVER_TLS_VERIFY` and `AHI_ACME_EMAIL` on the manager choose another ACME server, such as
  ZeroSSL; the tests use them to point at Pebble, Let's Encrypt's test server. A failed certificate stops
  apply at that phase with what to check (DNS, port 80), and a rerun carries on from there.
- **At home only** (decision 87): the install's own authority, created once, its key in the secret store.
  It carries a critical name constraint limiting it to the install's names: the hub's parent domain, or a
  private top-level name such as `lan`. A leaked key therefore cannot impersonate any other site. The hub's
  certificate lasts 397 days, under Apple's limit, and is reissued when its names change. The authority's
  certificate (never its key) is downloadable at `/api/v1/install/ca.crt`, with trust instructions for
  Windows, macOS, Linux, iOS and Android.

### A proxy for a hub used at home never contacts a certificate authority

NPMplus registers an ACME account every time it starts without one, with Let's Encrypt unless told
otherwise, and if that registration fails it stops for good. That has two consequences. A hub used only at
home, on a machine without internet access, would never get its proxy. And every LAN-only test install
registered a real account with Let's Encrypt, which the tests must never contact; it hit Let's Encrypt's
limit of 10 registrations from one address in three hours. For a hub used at home, the proxy is now pointed at
`https://acme.invalid/directory`, a name that cannot exist. Before its first start, an account placeholder is
put in its data volume, so it skips registering. A unit test checks that order, and nothing in the e2e tests points
at any authority but Pebble.

### Steps after apply

Checks that need the running hub are steps marked `after_apply`. They appear on the summary as pending
until they pass, and never block finishing (V1-UI-03):

- `proxy.adopt` (V1-PROXY-02) for an existing proxy. The hub is published on a host port (8080 unless
  answered otherwise) and the proxy's configuration is generated for Caddy, nginx and Traefik, with written
  steps for Nginx Proxy Manager and NPMplus.
- `reach.outside` (V1-PROXY-07) for a hub used away from home. It shows a one-line `curl` with a one-time
  token and passes when the hub says the token arrived.

Both rely on the hub's reachability checks, added in artisan-hub PR #9. An answer to a token only this hub
issued proves the request reached this hub, and the hub records whether it came through a proxy.

### Uploads

NPMplus sets no request size limit by default; the proxy host also says so explicitly. The generated nginx
configuration sets none, and Caddy and Traefik have none unless a buffering middleware is added. The e2e
test sends 150 MB through the managed proxy to the hub's model-file endpoint and checks that the hub itself
answered (the hub reads the whole upload before answering), not the proxy with a 413.

### Pebble's challenges

The e2e Pebble is told to treat every challenge as passed (`PEBBLE_VA_ALWAYS_VALID`), because a test
machine is not reachable from the internet. NPMplus's request, the order, and the issued certificate are all
real, and the test checks the hub is served a certificate from Pebble's authority.

## Slice 2b: Authentik

### Not skippable, two ways in, or run by the installer

Authentik is a question with `have` and `need`, and no skip while the hub signs in only through OIDC
(decision 80). With `have`, either the installer sets it up with one API token (`auth.connect`), or it
hands over a blueprint to import (`auth.blueprint`). Both are checked before apply by fetching the hub's
issuer discovery document, as the hub will. The token is used for that step and not kept. The hub's client
secret is made once and kept, so running the step again, or downloading the blueprint again, changes
nothing.

### What gets created

Two groups, `hub-admins` and `hub-users`, which the hub reads. One OAuth2 provider, confidential, with the
authorization-code and refresh grants, the hub's callback as its only redirect address, Authentik's default
implicit-consent and invalidation flows, its self-signed signing key, and the openid, email, profile and
offline_access scopes. Profile carries the groups. One application, `artisanhub`. Each object is found by
name first and changed only where it differs.

### The Authentik the installer runs

Server and worker from one pinned image, with their own pinned PostgreSQL. The worker gets no Docker socket:
only the manager ever has one (invariant 5). Authentik's first start makes `akadmin` with an API token for
the installer (`AUTHENTIK_BOOTSTRAP_TOKEN`) and no password. The owner chooses that password on Authentik's
own page, so the installer never holds it (see below). The installer puts `akadmin` in `hub-admins`, which
makes them the hub's owner at their first sign-in.

### The owner chooses akadmin's password from a one-time link (V1-AUTH-06)

Decision 98 meant the owner to choose the password in Authentik's initial setup. Authentik 2026.8 closes
that page as soon as it starts with any bootstrap setting: it applies its bootstrap blueprint and marks the
tenant as set up. That flag cannot be changed through the API. `/if/flow/initial-setup/` then answers
"Request has been denied", and `akadmin` has no password and no way to get one. CI missed it because its
sign-in tests use a separate person given a password over the API.

So the installer keeps the principle and changes the page. When it configures the Authentik it runs, and
never one the user runs, it also makes a recovery flow, `artisanhub-set-password`: a prompt for the password
twice, checked by Authentik's `default-password-change-password-policy` (or an equivalent it makes if that
is missing), a user write stage that never creates users, and a user login stage. It sets the default
brand's recovery flow to it. Each object is found by name first and changed only where it differs.

`POST /api/v1/install/auth/password-link` asks Authentik for a recovery link for `akadmin`, valid once for
30 minutes, with the bootstrap token. Authentik builds the link from the internal address the manager
called, so the manager swaps in Authentik's public name. It makes the flow first too, so an installation
made before this change gets it on first use. The link goes back to the screen only: it is not in the
state, the journal or the logs. The sign-in step on the summary shows a button for it, the link with a
copy button in case the new tab is blocked, and Authentik's address. The same button works later for an
owner who forgot the password. The generated manual guide uses Authentik's own `create_recovery_key`
command instead.

It is served at its own name, `auth.` beside the hub's by default, through the same proxy. A hub used at home
gets one certificate from the install's authority covering both names. For a hub used away from home, NPMplus
obtains one public certificate per name. With an existing proxy, Authentik is published on a host port (9000
unless answered otherwise), and the generated configuration serves both names.

### The hub trusts the install's authority

The hub fetches Authentik's discovery document and exchanges sign-in codes from the server side. With the
install's own authority, it has to trust that authority. artisan-hub PR #10 adds `HUB_OIDC_CA_PEM` for that,
alongside the system's own authorities. The installer sets it only for the managed Authentik behind the
managed proxy at home, which is why the authority is now made in the first apply phase, before the hub
starts. The authority's name constraint limits what that trust allows.

### The check that someone can sign in

`auth.signin` runs after apply and passes once the hub's workspace has an owner who signed in through
Authentik. The e2e tests sign in for real without a browser. They start at the hub's `/auth/login` and
answer Authentik's flows through its flow executor API, the same API Authentik's own pages use. Then they
follow the authorization back to the hub, and check the hub's `/api/me` reports the person as the
workspace's owner.

## Slice 3: backup and restore, the install guide, the screens

### The data is encrypted too (decision 100)

Decision 36 encrypts the secrets with the passphrase. A database dump holds password hashes, and
Authentik's holds the hub's client secret in the clear, so the data is encrypted as well, with the same
key. The plan and a manifest stay plain, so anyone can see what a backup holds and reuse the plan. The file
is a tar; each encrypted part is AES-256-GCM in 1 MiB chunks bound to the part's name and position, so a
backup cannot be cut short or rearranged without the key, and memory stays flat whatever the size. The
manifest carries a key check, so a wrong passphrase is told apart from a damaged file. Details are in
`backend/manager/archive.py`.

### Nightly backups run without the passphrase

Backups run unattended, so the manager keeps a key derived from the passphrase (scrypt) and its salt, in
its secrets, never the passphrase. Restoring needs the passphrase. The folder and passphrase are asked by
an after-install step, `backup.setup`, listed with the others on the summary.

### The backup folder is reached through helper containers

The manager runs in a container and cannot mount a new host folder without being restarted. Each read or
write of the backup folder is a short-lived helper container that binds it (busybox, the probe image).
That is also how the folder can change after install (V1-BACK-07). A backup is written under a hidden
name and renamed when complete.

### What each tier holds

- Databases: the hub's PostgreSQL, whether the installer runs it or not, dumped with `pg_dump` from a
  helper on the stack network; Authentik's database when the installer runs it; Spoolman's data volume,
  copied with Spoolman briefly stopped because it is a SQLite file.
- Full: also the hub's data volume and Authentik's data volume. The model files are
  not in this file but in copies beside it (see "The model files" below).

The proxy's data is not backed up: apply rebuilds the proxy host and its certificate from the plan.

### Restore

A restore fetches the backup, checks every encrypted chunk and decrypts it to the manager's volume before
it changes anything. Anything on this machine labelled with the backup's or the current install ID is
replaced only when confirmed. The manager takes on the backup's install ID. The secrets and the interview
state are written, the data volumes are refilled from the backup, and a normal apply runs with two hooks:
the hub's dump is loaded once its database answers and before the hub first starts, and Authentik's
database is started alone and loaded before Authentik first starts. A dump is only loaded into an empty
database (`RESTORE_DATABASE_NOT_EMPTY`), and each load is recorded so a resumed apply does not repeat it.

A new hostname is written through the plan. Steps that depend on it (`proxy.adopt`, `reach.outside`,
`auth.signin`, `auth.connect`, `auth.blueprint`) are marked to run again and are verified from the summary.
When a new name falls outside the install's authority's name constraint, the authority is remade, and
devices have to trust the new one. The folder the backup came from becomes this machine's backup folder.

### The nightly schedule

A thread in the manager checks every minute whether tonight's backup is due: backups set up, the
installation finished, past `AHI_BACKUP_HOUR` (03:00 by default, in the manager's `TZ`), and not yet run
today. It runs the full tier, copies the model files, then applies retention. A failed backup is recorded with
its catalogue code and shown on the summary; a backup that worked but could not remove older ones shows the
warning `BACKUP_PRUNE_FAILED`. Retention reads the date from each file's name, so it only ever touches
backups the installer named for this installation.

### The model files

The hub's library (STL, 3MF, G-code) is often far larger than everything else, and hardly changes from one night to
the next, so it is not in the backup file. restic copies it to `openprinthq-<install id>-models` at the backup place:
whole the first time, after that only what is new or changed (V1-BACK-09). It runs in its own image for a folder, and
inside rclone's container for a bucket or an SFTP server, so both use the settings the backups use. Its password is made
from the backup key, so the passphrase opens both. On until the owner turns it off.

Each backup goes with the first copy made after it, or the last one before it, and a copy goes when the last backup it
belongs to does. A restore brings the copy back in the apply, before the hub starts. Files on the machine that the copy
does not hold always stay; one that is on both sides becomes the copy's only when the copy was made in the same night's
run as the backup. A first copy is only ever made at a new place: when earlier copies are missing there, the disk is most
likely not mounted, and it says so instead of starting again.

A backup from before this could hold the library itself; restoring one still works.

### Changing the backup folder

The new folder is checked by writing to it first. Moving uses one helper that binds both folders; `mv`
across disks copies and then removes. The choice, moved or left, is recorded with the date in the backup
journal and shown in the state.

### The install guide (V1-DOC-01)

`manager/guide.py` writes `backend/tests/golden/manual/install-guide.md` from the installer's own
definitions: the containers with their pinned images, aliases, volumes and published ports; the apply
phases in order, each with how to do it by hand; every container's settings, with secrets described rather
than given; and every v1 guide-and-verify step. Each apply phase must have its manual text, so a new phase
cannot ship without one.

### Errors are always catalogue entries (V1-DOC-02)

The API answers every error from the catalogue: refusals, malformed bodies, unknown paths and methods,
and unexpected exceptions, whose message is never shown or logged, only its type. The UI shows the
catalogue message and what to check, with the detail folded away. The one error the UI makes itself, when
it cannot reach the manager, is in the catalogue too, with the same words.

### The screens (V1-UI-01 to V1-UI-04)

The UI is a SvelteKit single-page app and only a client of the install API. One page follows the
interview's stages; a stage's heading takes focus when the stage changes, so a screen reader hears where it
is. Steps after apply, and steps a restore asks to run again, are listed on the summary as still to do and
verified there. Backups and changing their folder are on the summary; restoring has its own page.

The Playwright tests drive the screens against `backend/tests/support/uiserver.py`: the real install API
and interview over the unit tests' fakes, with a test-only route to start a scenario. So the screens are
tested against the real state machine, and no UI test touches Docker. Each screen is checked with axe for
serious and critical violations, and the main path is walked from the keyboard.

## The installer's own sign-in (V1-MGR-06, V1-MGR-07)

### Why a service account of its own

The manager holds the Docker socket and can make a one-time administrator link for the Authentik it runs,
so anyone who could reach port 18367 could take over the machine. It cannot sign people in through
Authentik: it is the tool that installs Authentik and repairs it when it is broken, before it exists and
after it fails. So it keeps one service account of its own, `installer`, which it makes on its first start.
Nothing is created by hand: every start while no browser is signed in writes a new one-time link to the
manager's log, so a link lost with rotated logs comes back with a restart, and host commands
(`docker exec ... signin-link`, `api-token`, `signout-all`) cover a lost link, scripts and a leaked link.
The commands run the same entry point as the manager, `python -m manager` in the source image and
`/app/artisanhub-manager` in the compiled one, and the build stage runs them in both.

### Sessions are kept on the server

Sessions are random ids in the cookie, with their SHA-256 hashes and end times in `signin.json` in the data
directory (mode 0600). Signed tokens with a per-install key and a generation counter would avoid the file,
but the server store was chosen because revoking is exact and simple: signing one browser out removes one
entry, signing out everywhere empties the list, and a host command in another process does the same by
editing the same file. There are only ever a few sessions, and the file is written at most once an hour per
session when it is renewed, so the cost is nothing. There is no key to protect or rotate.

The file is separate from the secret store on purpose. The install reads, changes and saves the secret store
whole, so a host command writing it while an apply runs could be undone; every change to `signin.json` is a
read, change and atomic write under an exclusive lock on `signin.lock`. The secret store also goes into
backups, and a restore should not bring back who was signed in.

### The secrets

Sign-in codes, session ids and the API token are each 256 random bits. Only their SHA-256 hashes are kept:
a slow password hash adds nothing to a random secret of that length. They are compared in constant time.
The code travels in the link's fragment (`/signin#<code>`), which a browser never sends to a server, so it
never reaches an access log; the sign-in page takes it out of the address before posting it.

### What is open and what is protected

The middleware protects every path under `/api/` (and any route added later) except the three sign-in and
health calls listed in `install-api.md`; the screens load without sign-in so the sign-in screen can show.
FastAPI's ReDoc and OAuth redirect pages, which sat outside `/api`, are turned off; the API docs stay at
`/api/docs`, behind the sign-in. A unit test walks every route the app has and fails if one outside `/api`
appears or one under it answers without sign-in.

The cookie is HttpOnly and SameSite=Strict but not Secure: the manager is served over plain HTTP on the
owner's own network (decision 74), and a Secure cookie would never come back. Against cross-site requests,
a change made with the cookie must also carry `X-Installer: 1` or a JSON body, which a page on another site
cannot send without the browser asking first; signing in needs the same, and signing out needs a session.
Failed sign-in attempts are limited to 10 a minute per client, kept in memory.

### Tests

The unit tests use a client signed in with the API token (`tests/support/api.py`) rather than weakening the
sign-in. The fake manager for the UI tests runs the real sign-in and has a test-only route that hands out a
code, as `signin-link` does; each UI test signs in first through the screens' own call.

## OrcaSlicer storage, step 1: Files, the library and Send to hub (V2-ORCA-07, V2-ORCA-08)

Decisions 188 and 189 of the installer decision log (round 38), taken while building it on 2026-11-12.

188. **Everything a desktop's person sees is under `/config/Files`, and every desktop's mounts come from one
     function.** Selkies' file panel serves a single folder for both uploads and downloads (`FILE_MANAGER_PATH`),
     so the separate Uploads and Exports folders of the plan could not both be reached from the browser.
     `/config/Files` holds the hub's library read-only at `Library` (the same volume GyroidHub reads, so hub
     and GyroidHub files are both there), `Exports` (OrcaSlicer's default export folder), the outbox at
     `Send to hub`, and shared folders at `Shared/<name>` (step 3); a browser upload lands at the top of
     `Files`. The desktop's settings stay at `/config` in the volume they were in, so an existing desktop keeps
     its printers and profiles. `manager.desktop_mounts.desktop_mounts(plan, secrets, person, groups)` is the
     only place a desktop's mount list is built; per-person desktops (step 2) and shared folders (step 3) add
     to it there. Names that become volume names are lower-case `[a-z0-9][a-z0-9_.-]{0,62}`, so two people
     never share a volume (`ORCASLICER_NAME_INVALID`). The desktop image sets the folders' owner, OrcaSlicer's
     bookmarks and its default export folder at each start, never touching a person's own choices.
189. **Who sent a file to the hub is told by where the outbox is mounted, never by anything inside it.** The
     shared desktop writes to the volume `orcaslicer-outbox`, which the hub's worker reads as
     `/srv/orcaslicer-outbox/shared` and credits to "OrcaSlicer in the browser". A person's own desktop (step 2)
     sees only its `<uid>` folder of a second volume, `orcaslicer-outbox-people`, read by the worker as
     `people/<uid>`; a folder there that is not one of the hub's people is left alone. Two volumes, because a
     shared desktop mounting the root of a volume that also held people's folders could write as anyone. Only
     the hub's worker mounts the outbox, not its web server. Every 30 seconds it takes each 3MF, STL, STEP, OBJ
     or G-code file that has not changed for 5 seconds, up to 500 MB (the clipper's limit), as a new draft
     model with its licence unknown, and removes it from the outbox; anything else moves to `Not sent` beside
     it with a `.txt` note saying why. The full backup keeps the outbox.

## OrcaSlicer storage, step 2: a desktop for each person (V2-ORCA-09, V2-ORCA-10)

Decisions 190 to 193 of the installer decision log (round 38), taken while building it on 2026-11-12.

190. **Per-person desktops are an option of the OrcaSlicer component, chosen by the machine.** `desktops` is
     `per-person` or `shared`. Per-person is offered with at least 8 GB of memory and Docker Engine 26 or newer
     (volume subpaths, for each person's own outbox folder), and is the default there; below that only the
     shared desktop is offered (decision 158's small machines). The owner can change it after the install on
     the summary. Running desktops are capped by memory: about 1.5 GB each, after 2 GB kept for the stack; over
     the cap a person sees who is using one, and only the owner may stop someone else's.
191. **Only the proxy, after Authelia, can ask for a desktop, and only for the person Authelia signed in.**
     The manager alone holds the Docker socket (invariant 5), so it starts desktops; the hub never calls it.
     The manager listens for desktop calls on a second port, 18368 (the gate), bound only to its address on
     the gate network, an internal network with nothing on it but the manager and the proxy: no browser,
     desktop or other service can open a connection to it. The proxy forwards only
     `/apps/orcaslicer/_desktop` there, after Authelia's forward-auth has said yes, and it takes the browser's
     own `Remote-*` headers off before setting them from Authelia's answer, so the login the gate sees cannot
     be chosen by the browser. The gate checks that login in LLDAP again (owner groups or `orcaslicer-users`),
     answers for it alone, and exposes only start, status and stop of desktops, plus listing and removing
     people's desktop files for an owner; no plan, secret or other manager call is reachable through it.
     Calls that change something need the `X-AHI-Desktop` header, which a page on another site cannot send
     without a preflight the gate does not answer, and are refused from another site. A person's desktop is
     not on the gate network and its range is refused by the proxy, so a desktop cannot ask for anything.
192. **Each person's desktop is alone with the proxy, and the proxy picks it by login.** Container
     `ahi-<install>-orcaslicer-desk-<login>`, network `...-desk-<login>-net` (internal, a slice of one /20 pool
     the proxy refuses as a whole except the farm's print host, as V2-ORCA-06 does for the shared desktop),
     `/config` their own volume `ahi-<install>-orcaslicer-home-<login>`, and the mounts `desktop_mounts` gives
     the login, its LLDAP groups and the hub's shared folders. A desktop is made again at each start, so a
     change of groups or folders takes effect at the next start. It is removed (never its volume) after 30
     minutes with no connection.
193. **The shared folders come from the hub when a desktop starts, read by the manager.** The manager reads
     `GET /api/platform/shares` with the hub key it already holds and passes the list to `desktop_mounts`
     (step 3 mounts them). An older hub (404) has none. A hub that cannot be asked does not stop the desktop:
     it starts without shared folders and the manager logs why. Moving from the shared desktop copies its
     settings to the first owner's own volume and keeps the original until the next full backup; removing a
     person never deletes their files, which the owner removes from People.

## OrcaSlicer storage, step 3: shared folders by LLDAP group (V2-ORCA-11, V2-ORCA-12)

Decisions 194 to 196 of the installer decision log (round 38), taken while building it on 2026-11-12.

194. **The hub owns shared folders; the manager reads them.** The hub has no channel to the manager and none is
     added: the trust runs from the manager to the hub only. The hub keeps the folders (slug, name, marked for
     removal) and makes their LLDAP groups `share-<slug>-read` and `share-<slug>-write` itself, as it does
     `orcaslicer-users`; the owner gives each person none, read or write on People, and owners always write.
     The manager reads `GET /api/platform/shares` with the key setup made (the hub accepts it there, and for
     forgetting a folder, beside its owner; no other key) when it starts a person's desktop.
195. **What a desktop mounts is decided by the manager from the slug and the login's groups.** The groups are
     named from the slug, never taken from the hub's answer, so a list cannot hand anyone a group of another
     kind; a slug outside `[a-z0-9-]` is dropped and a name that could leave `Files/Shared` (a slash, `..`,
     control characters) is replaced by the slug. A folder is the volume `ahi-<install>-share-<slug>`, made
     the first time anyone needs it, mounted by its `files` folder (Docker's volume subpath), which belongs to
     the desktop's user; read-only for read. One shared desktop mounts none: it cannot tell people apart. The
     full backup holds every folder.
196. **A folder's files are removed only on the installer's summary, after typing its name.** The hub only
     marks a folder for removal (it leaves People and every desktop started after; the owner can keep it
     again). The summary lists folders the hub marked, or no longer lists, that have files here; the owner
     types the name, the manager removes the volume and tells the hub to forget the folder and its groups.
     An apply never removes a folder's files. Docker refusing a volume still mounted becomes
     `ORCASLICER_SHARE_IN_USE`; files removed while the hub could not be told is finished by trying again.

## OrcaSlicer in the browser reaches the internet (V2-ORCA-13)

Decisions 197 to 199 of the installer decision log (round 38), taken while building it on 2026-11-12, after
James answered that the desktops get internet access.

197. **A router on the desktops' networks, not rules on the host.** Three ways were weighed. Rules in Docker's
     `DOCKER-USER` chain, put there by a helper with the host's network, are lost at every reboot and come
     back only when the manager runs again, while Docker restarts the shared desktop on its own before that:
     for that while a desktop on a network with a route out would reach the LAN, which is failing open. An
     HTTP proxy keeps the desktop's network internal, but programs that do not use a proxy (the Bambu network
     plugin's MQTT among them) would not work. So the desktops' networks stay internal and one more container,
     the router, joins each of them under no name; its own way out is a network of OrcaSlicer's, not
     internal, with nothing else on it. It is the desktop's own image (which has nftables and iproute2, so no
     new image), running only a script that loads its rules before anything else and stops if it cannot,
     with `NET_ADMIN` and no other capability and IP forwarding in its own namespace. It forwards only from
     the desktops' side, only to public IPv4 addresses (never the private, CGNAT, loopback, link-local,
     reserved or documentation ranges, nor IPv6), with its own address, and takes nothing in. The proxy
     stays where it was and refuses the desktops' ranges as before; the print host is unchanged.
198. **The manager gives each desktop its way out, rules first, from outside the desktop.** A desktop is
     never given `NET_ADMIN`. The manager runs one privileged `docker exec` in it (the privileges are that
     command's alone): rules in the desktop's own namespace (the same ranges dropped, its own network and
     loopback allowed, plus the public addresses of the installation's own names so it cannot come back in
     from outside), then its default route through the router, then the hub's name pinned to the proxy in
     `/etc/hosts` and public resolvers (1.1.1.1, 9.9.9.9) in `/etc/resolv.conf` with a marker. Docker's own
     resolver does not answer outside names for a container on internal networks only, and the machine's
     own resolvers are on its LAN, so public resolvers are the ones a desktop can use. This happens only
     after the router's rules are seen loaded, at every desktop start, after every apply and every minute
     when the route or the marker is missing (a restart). So a desktop starts with no way out, gets one only
     with rules in place, and loses it whenever it or Docker restarts until the manager is back; a router
     that lost its rules still meets the desktop's own. Nothing depends on the host's rules, so a reboot
     leaves nothing open.
199. **Always on, no setting.** James asked for internet access; nothing asks for it off, so the interview
     has no new question. Removing OrcaSlicer removes the router and its network with it. The router is the
     one member of a desktop network beside the proxy that V2-ORCA-06 did not have; it answers nothing, so
     a desktop still reaches nothing of the stack's.

## What the screens say, from the review of `sha-3104f1b` (B27 to B32, round 39)

At James's "make all the changes build and publish the fixes" (2026-11-12 22:16).

200. **The shop's name moves to "Your hub".** With one team per installation (B25) the name is the shop's,
     not a first team's, and it belongs with the hub's own name rather than with the print farm. The step
     is renamed "Your hub" and asks for it first. The plan's field stays `workspace_name`, since the hub's
     setup API and the sign-in page already read it; only the API body and the screens changed.
201. **PostgreSQL by name and by version, from the pinned image.** `POSTGRES_VERSION` is read from
     `POSTGRES_IMAGE`, so the screens, the guide and the image cannot disagree. A PostgreSQL the user runs
     must be the same major or newer: the hub is built and tested on that one, and nothing older was ever
     checked, so no older version is promised. The check is a `SHOW server_version_num` before the read and
     write test; a server that does not answer it is left to that test.
202. **OpenPrintHQ named once.** The farm's card says OpenPrintHQ Farm is a fork of OpenPrintHQ, so an
     OpenPrintHQ someone runs still connects; nowhere else on the screens or in messages. The license list
     keeps naming it, as the license requires. Identifiers (`openprinthq` as a component name and farm
     value, the `openprinthq-*` containers and groups, `OPHQ_*`) stay: renaming them would change existing
     installations' containers, groups and backups for no one's benefit, and messages that name a container
     say it is OpenPrintHQ Farm's.
203. **Resend's free plan, as published.** The numbers are the ones resend.com's pricing page gave on
     2026-11-12 (3,000 emails a month, 100 a day); they are in one string in `components.py` with that date
     beside it, to be checked when Resend changes its plans.
204. **Team mode for the farm.** An installed farm is always one team's, so the installer sets
     `OPHQ_TEAM_MODE=1`; the farm's and the hub's changes (B32) give everyone the owner's printers, limited per
     person by the hub's owner. The desktop choice's words follow.


## CI side by side (V0-SCAF-05, V0-SCAF-08)

Taken at James's go on 2026-11-15 ("1-5 do it now"): runs took 20 to 22 minutes in one job, 13 of them the end
to end suite, and 2 of the last 5 runs needed a second attempt.

205. **CI's jobs run side by side on ci01, which has five runners**, and stop fighting over the machine.
     - The jobs are scope, lint/secrets/unit, ui, e2e in three shards, hub contract/build, and the
       traceability report over every job's reports. The shards take modules whole, balanced by measured
       seconds in `backend/tests/e2e-weights.json`; a unit test keeps that file to the e2e modules.
     - Each job has a tag (`AHI_JOB`) in its run ID, so names and install IDs never meet another job's, and
       `cleanup.sh` removes only its own job's resources, plus any CI leftovers over two hours old, which
       only a cancelled run leaves.
     - Test installs let Docker pick their host ports (`real_driver(any_host_port=True)`), so nothing in CI
       holds 80 or 443: a cancelled run's proxy on port 80 is what failed the next run's full install. The
       build suite's existing-proxy ports and the dev environment's are picked per run as well.
     - ci01's Docker hands out 256 networks of /24 instead of its default /16s (REPO_RULES.md):
       the build stage had leaked 13 unlabelled networks, nearly exhausting the default pool. The build
       network is labelled now.
     - The unit suite runs on 4 xdist workers, by module; the trace plugin writes one file per worker.
       Playwright's packages are baked into an image tagged by the lock file's hash.
     - `tools/ci_scope.py` skips ui and e2e for a change to documentation only, e2e for one to the
       frontend only, and both for a push to `main` whose tree a pull request head that passed already
       had. A pull request is merged only when up to date with `main` (`merge_when_green.py`), so a squash
       merge's tree is its head's. The report then requires only what ran, and a nightly run on `main`
       runs every stage.
     - A desktop is ready only once its page and health check answer under its path, not when its port
       listens: in between its web server answers 404, which a person's page reloaded into, and which made
       the per-person desktop test flaky.
     - `scripts/ci/precheck.sh` runs lint, unit and the e2e modules and screens a change touches, in
       about a minute and a half, before a push.

## CI on GitHub's machines (V0-SCAF-05, V0-SCAF-08)

218. **CI runs on GitHub's own machines, and no self-hosted runner serves this repository.** Replaces decision 77,
     which chose ci01 because minutes were billed while the repository was private. It has been public since
     2026-12-07: the minutes are free, and anyone may open a pull request whose code would have run on ci01.
     - Only `runs-on` changed. Every stage already ran in containers, with nothing on the machine but Docker.
     - Each job has a machine to itself, so pull requests no longer wait for each other. The job tags and the clean-up
       of decision 205 stay: they are what lets the same scripts run by hand.
