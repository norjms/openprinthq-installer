# The install API, version 1

The interview is a state machine over one document, exposed under `/api/v1/install/` (V1-MGR-04). The
manager's own interface is a client of this API and nothing else, so anything the interface does, a
script can do too.

## Signing in

Every call under `/api/` needs the installer's sign-in (V1-MGR-06), except `GET /health`,
`POST /api/v1/auth/signin` and `GET /api/v1/auth/status`. Without it the answer is `401` with
`AUTH_REQUIRED`. There are two ways to be signed in:

- **A script** sends the service account's API token: `Authorization: Bearer <token>`. The token is made
  on the host with `api-token` (see `running-the-manager.md`), shown once, and replaced by the next one.
- **A browser** opens a one-time sign-in link and holds a session cookie (HttpOnly, SameSite=Strict, 30
  days, renewed on use). A request that changes something with only the cookie must also carry the header
  `X-Installer: 1` or a JSON body (`Content-Type: application/json`), or it is refused with `403`
  `AUTH_NOT_FROM_SCREENS`. Requests with the token are exempt.

| Call | Body | Does |
|---|---|---|
| `POST /api/v1/auth/signin` | `{"code": "..."}` (JSON) | Spends a one-time code and sets the session cookie. A wrong, used or expired code is `401` `AUTH_CODE_INVALID`, without saying which. After 10 failures in a minute from one client, every attempt from it is `429` `AUTH_TOO_MANY_TRIES` until the minute has passed. |
| `GET /api/v1/auth/status` | none | `{"signed_in": true or false}` for this browser's cookie, and nothing more. |
| `POST /api/v1/auth/signout` | none | Ends this browser's session. |
| `POST /api/v1/auth/signout-all` | none | Ends every session and cancels links not used yet. The API token keeps working. |

The paths under `/api/v1/auth/` carry the same guarantee as the install API, and are pinned in the same
golden file.

## Stability guarantee

Within version 1:

- No path below is removed or renamed, and no request field is removed, renamed or made required.
- New request fields are optional. New response fields may appear; clients ignore what they do not know.
- Error codes come from the error catalogue and are never removed or renamed (V0-ERR-02).

A change that breaks any of this is version 2, under `/api/v2/install/`, with version 1 kept alongside
it for at least one release. The list of paths is pinned by `backend/tests/golden/install_api_routes.txt`.

## The license agreement

Once signed in, the installer's license agreement comes first (B9, decision 134). Until it is accepted,
every call under `/api/v1/install/` that changes something is refused with `403` `LICENSE_NOT_ACCEPTED`;
reading is open. It is accepted once per installation.

| Call | Body | Does |
|---|---|---|
| `GET /license` | none | `version`, `title`, `text` (Markdown), its `sha256`, the `components` the installer can set up (`name`, `what`, `license`, `url`), and `accepted`: `null`, or the record kept (`version`, `sha256`, `accepted_at`, `by`: `browser session` or `api token`). |
| `POST /license/accept` | `{"version": "1"}` | Accepts the agreement shown. A version other than the current one is `409` `LICENSE_VERSION_CHANGED`. Accepting again keeps the first record, and an installation that accepted an earlier version is not asked again. |

## The store

| Call | Body | Does |
|---|---|---|
| `POST /store/password-link` | none | For the store the installer runs, once it is set up: `{"link", "expires_in_minutes", "user"}`, a one-time link to WordPress's own page for choosing the store administrator's password (V2-STORE-07). Handed back only, never stored. `STORE_LINK_NOT_YET` before then. |
| `GET /store-connector` | none | The hub's connector for an existing WooCommerce, made for this hub, as `artisanhub-connector.php` to put in its `wp-content/mu-plugins` (V2-STORE-08). |

The store's answer in `POST /components` is `{"store": {"choice": "have" or "need" or "skip"}}`; left out, it is
`skip`. Installed (`need`), it also carries `hostname` (its own public name), `store_title`, `store_email`,
`store_country` (`US` or `US:IA`), `store_currency` (`USD`), `store_weight_unit` (`kg`, `g`, `lbs`, `oz`),
`store_dimension_unit` (`m`, `cm`, `mm`, `in`, `yd`), `store_taxes` and `store_public` (customers reach it from
the internet); it needs the proxy the installer runs (`STORE_NEEDS_MANAGED_PROXY`).

## The state

`GET /api/v1/install/state` returns everything a client needs, and every `POST` returns the same
document after its change:

| Field | Meaning |
|---|---|
| `api_version` | `1`. |
| `install_id` | This installation's ID, fixed from the first call. |
| `license` | `accepted` (true or false) and the current `version`. |
| `stage`, `stages` | Where the interview is, and the order: `access`, `preflight`, `components`, `steps`, `apply`, `summary`. There is no farm question: OpenPrintHQ Farm is the only farm, and OpenPrintHQ Farm is always a component question (`openprinthq`). |
| `answers_open`, `name_open` | After an installation or a change that failed: whether the earlier answers can still be changed with `/back` (until the hub is set up), and whether the hub's name can with `PUT /hostname`. |
| `installed` | Whether the installation has finished once. |
| `preflight` | The printer address given and each check, in the order shown (Docker Engine, Compose, processor, disk, ports 80 and 443, printer): `id`, `title`, the `requirement` it checks against, `status`, `detail`, and `error` or `warning` with the catalogue `code`, `message` and `check` list. |
| `access` | `shop_name` and `shop_name_help` (B27), `dns_help` (`title` and `paragraphs`: keeping the domain's DNS on Cloudflare, Cloudflare as registrar, and what any other DNS host means by hand; B34), `away_from_home`, `hub_hostname`, `hostnames` (the one name this installation serves, `hub`), `auth_url`, `farm_url` and `orcaslicer_url` (where Authelia, OpenPrintHQ Farm and the OrcaSlicer desktop are served, paths of the hub's name, decision 133), `laser_url` (OpenPrintHQ Laser, when Laser Crafting is chosen), and `name_warning`: for use away from home, a sentence when the hub's name had no DNS record when it was given (B11), otherwise `null`. |
| `components` | The `questions` (with each one's `choices`, `labels`, `skip_consequence`, an `about` line (round 39: the database's PostgreSQL version, why Resend), and whether "Install it" is `recommended`) and the `answers`. The OrcaSlicer desktop (`orcaslicer`, round 30) is optional: `need` or `skip`, and left unanswered it is not installed. `crafts` lists the optional crafts (V2-CRAFT-01): `name`, `title`, `about` and whether it is `chosen`. |
| `steps` | Each guide-and-verify step this installation needs: explanation, link, fields, `downloads`, whether it runs `after_apply` (from the summary, once the hub is up), what it asks the user to `show` (such as a command), an optional `action` (`id`, `label`, `path`, `note`: a button that posts to `path` under this API and opens the `link` it answers with), a `rerun_note` saying why it is pending again after a restore onto a new name (empty otherwise), and its `result`. |
| `tls` | For the managed proxy: `mode` (`acme` or `lan`), and for `lan` whether the install's own authority is ready, its `download`, and `trust_instructions` per operating system. |
| `pending` | Steps still `blocking` the installation, and deferred ones to do `later`. |
| `plan` | The plan, once built. Never contains a secret. |
| `apply` | The apply journal, once started: its `state` and each of its `phases` (`id`, `title`, `status`, `error`). The running phase may carry `progress`: a `fraction` from 0 to 1 that never goes back and a `detail` line, such as the image being downloaded and its bytes, or how long a service has been waited for and the time allowed (B10). |
| `rerun` | Steps a restore marked to run again because what they checked changed, such as the hostname. They are verified from the summary and listed under `pending.later` until they pass. |
| `backup` | From the summary on: the backup `folder`, whether backups are `set_up`, the `tiers`, the backup `running` now, the `last` one (with `error` as a catalogue entry if it failed) and the `last_success`. |
| `orcaslicer_update` | From the summary on, with the OrcaSlicer desktop: the desktop's `running` tag (`2.6.0-ls54`) and OrcaSlicer `version`, an `offer` when OrcaSlicer's latest release is newer (`version`, `desktop_tag`, `desktop_image`, `slicer_image`, each image by digest), `checked_at` and the last check's `error` (V2-ORCA-17). |
| `release` | From the summary on: the release `running`, the `train` and whether updates are `automatic`, each train's release in `trains`, the one `available`, what an automatic update is `waiting` for, the `update` going on with its steps, and the `last` one's result (V2-TRAIN-02, [release-trains.md](release-trains.md)). |
| `secrets` | Which secrets are set, as `{reference: true}`. Never a value (V1-MGR-03). |

## Calls

| Call | Body | Does |
|---|---|---|
| `POST /preflight` | `{"printer_address": "192.0.2.10:7125"}` (optional) | Runs the checks; can be run again any time before apply. |
| `POST /preflight/continue` | none | Moves on, if no check failed. |
| `POST /access` | `{"away_from_home": false, "hub_hostname": "hub.example.org", "shop_name": "Artisan Prints"}` | Records the shop's name (1 to 120 characters; B27) and how the hub will be reached. The first question (B34); then the checks. |
| `POST /components` | `{"answers": {"database": {"choice": "need"}, "proxy": {"choice": "need"}, "spoolman": {"choice": "have"}}, "crafts": ["laser"]}` | `have`, `need` or `skip` per component, and the optional `crafts` (V2-CRAFT-01): `laser`, `sublimation`, `graphic_art`; left out, the crafts chosen before stay. Laser Crafting needs the proxy the installer runs (`LASER_NEEDS_MANAGED_PROXY`). The database takes `"method": "adopt"` or `"manual"` with `have`. The proxy takes `have` or `need`. With `have` it optionally takes `"hub_port"` (default 8080) and `"upstream"`, `"auth_port"` (default 9091) and `"auth_upstream"` for Authelia, and `"ophq_port"` (default 8088) for OpenPrintHQ Farm's router when the installer runs it. Signing in is not a question (round 29): Authelia, with LLDAP behind it, is part of every installation, and an `auth` answer of `need` from older clients is ignored. |
| `POST /crafts` | `{"crafts": ["laser"]}` | After the install (V2-CRAFT-04): the optional crafts, `laser`, `sublimation` and `graphic_art`. The plan changes and is applied again (202): Laser Crafting installs or removes OpenPrintHQ Laser at `/apps/laser`, and the hub turns on each craft added. |
| `PUT /hostname` | `{"hostname": "hub.example.org", "anyway": false, "away_from_home": false}` | After the install (V2-NAME-01): the hub's name. The plan is applied again with it (202), keeping all data. `HOSTNAME_NOT_FOUND` when this machine cannot find the name, unless `anyway` is true. `away_from_home` (optional) corrects where the hub is used as well, only while the first installation has not finished (V2-NAME-02). |
| `POST /express` | `{"shop_name", "hub_hostname", "away_from_home", "store_hostname", "username", "name", "email", "password", ...}` | The express install (B47, V2-EXPRESS-01): every component installed, and the answers and checks of `/access`, `/preflight`, `/preflight/continue`, `/components`, `/accounts/seen` and each step's `/verify` made in turn, then `/apply`. Optional: the store's settings, `orcaslicer_desktops`, `crafts`, `cloudflare_token`, `resend_api_key`, `mail_sender`, `mail_test_to`, `backup_folder`, `backup_passphrase`, and `start` (default true). It stops at the first step whose check fails; the state says where, in `express.stopped_at`. Returns 202. |
| `POST /steps/{id}/verify` | `{"values": {"field": "value"}}` | Runs one step's check and records the result. |
| `POST /steps/{id}/defer` | none | Leaves a deferrable step for later. |
| `POST /back` | `{"stage": "access"}` | Returns to an earlier stage, keeping answers. Not after the hub is set up. |
| `POST /apply` | none | Starts the installation in the background (202). |
| `GET /apply` | none | The apply journal: `state` and each phase's `status`, `started`, `finished` and `error`. |
| `GET /proxy-config/{kind}` | none | For an existing proxy, its configuration: `caddy`, `nginx`, `traefik`, or `npm` for written steps (V1-PROXY-02). |
| `GET /ca.crt` | none | The install's own certificate authority, for a hub used at home (V1-PROXY-05). The certificate only. |
| `GET /backups` | none | The `backup` part of the state. |
| `GET /backups/list` | `?folder=/srv/backups` (optional; the backup folder by default) | The backups in a folder: `name`, `size` and `modified`, newest first. |
| `POST /backups` | `{"tier": "full"}` | Starts a backup in the background (202). `databases` or `full`. `"models": true` or `false` copies the model files or not, whatever is chosen for the nightly ones (V1-BACK-09); `include_library` is the older word for it. |
| `POST /backups/models` | `{"on": true}` | Whether the nightly backup copies the model files: on until turned off (V1-BACK-09). `backup.models` in the state says `on`, the `last` copy (`state`, `at`, `files`, `size`, `added`, or `error`) and the `last_success`; `backup.running.models` is the percentage while one runs. |
| `POST /backups/folder` | `{"folder": "/mnt/nas/backups", "move": true}` | Changes the backup folder after install, checked by writing to it. `move` says whether the backups already made go with it or stay; the choice is recorded in `backup.folder_changes` (V1-BACK-07). `credentials`, as below, for a bucket or a server the backups do not use yet; `BACKUP_KEYS_MISSING` without them. A long answer (see below). |
| `POST /backups/list` | `{"folder": "s3://bucket/folder", "credentials": {"access_key": "...", "secret_key": "..."}}` | The backups at a folder, a bucket or an SFTP server (`"credentials": {"password": "..."}`), with credentials that never go in a URL (round 29). |
| `POST /restore/check` | `{"folder": "...", "name": "...", "passphrase": "...", "credentials": {...}}` (credentials only for a bucket or an SFTP server) | Opens and checks a backup without changing anything: when it was made, its tier, install ID and hostnames, what restoring it `replaces` on this machine and what it `keeps`. `model_files` is `restored`, `kept` (the ones on this machine stay) or `missing`; `models` is the copy that comes back, `models_error` why the copies cannot be read. A long answer. |
| `POST /restore` | the same, with `"hostnames": {"hub": "...", "auth": "..."}` (optional) and `"confirm": true` | Restores a backup, onto new hostnames if given, then applies it in the background (202). Refused with `RESTORE_CONFIRM_NEEDED`, naming what would be replaced, unless confirmed (V1-BACK-06). `"without_models": true` goes on when the copies of the model files cannot be read. A long answer. |
| `POST /orcaslicer/update/check` | none | Reads OrcaSlicer's latest release now (the manager also does every 12 hours) and answers `{"orcaslicer_update": ...}`. The first time a newer release is seen, the hub gets an `update_ready` alert (V2-ORCA-17). |
| `POST /orcaslicer/update` | none | Installs the release on offer: its two images go into the plan and the update is applied (202), replacing the desktop, its router and the farm's slicing service; volumes stay. Once done, the hub's alert closes. `ORCA_UPDATE_NONE` when nothing newer is on offer. |
| `GET /standby` | none | The `standby` part of the state (V2-STBY-01): `role` (none, `main`, `standby` or `stopped`), `error`, `address`, and by role what the page shows: `watch` and the standby last `seen`; or the `copy` held, `models` (the model files: `state` is `none`, `copying`, `updating` or `done`, with `percent`, `at` and `size`), `images`, `main` and `ready`; or `taken_at`. |
| `POST /standby/watch` | `{"on": true}` | On the main server: copy the databases every hour for a standby server, or stop. |
| `POST /standby/follow` | `{"folder": "...", "passphrase": "...", "credentials": {...}, "confirm": false}` | Makes this machine the standby of the hub whose backups are there. `confirm` only on a server whose hub another one took over: its own copy of the hub is removed, except what no backup holds, such as the model files. |
| `POST /standby/check` | none | Looks at the backup place now (202). |
| `POST /standby/leave` | none | No longer a standby: the copy is removed. |
| `POST /standby/take-over` | `{"other_is_off": true}` | Runs the hub here from its newest copy (202). `STANDBY_MAIN_ANSWERS` while the main server does. |
| `POST /standby/run-here` | `{"other_is_off": true}` | On a server whose hub was taken over: runs it here again. |
| `GET /machine` | none | The machine itself (V2-MACH-01): its `os` and `kernel`, `started_at`, `restart_needed`, the `updates` waiting (`name`, `from`, `to`, `security`), `can_update`, `can_restart`, `appliance`, the last `update`'s state (`none`, `running`, `done` or `failed`), `restarting` and `checked_at`. `MACHINE_UNREADABLE` when the machine does not answer. |
| `POST /machine/check` | none | The same, after reading the system's package lists again. `MACHINE_LISTS_UNREACHABLE` when that fails. |
| `POST /machine/update` | none | Installs the system's updates (202, V2-MACH-02); `GET /machine` follows it. `MACHINE_PRINTING`, `MACHINE_UPDATE_RUNNING` or `MACHINE_NO_UPDATES` when it does not. |
| `POST /machine/restart` | none | Restarts the machine (202, V2-MACH-03). `MACHINE_PRINTING`, `MACHINE_UPDATE_RUNNING` or `MACHINE_NO_RESTART` when it does not. |
| `POST /release/check` | none | Reads the release trains now and answers `{"release": ...}` (V2-TRAIN-03). |
| `POST /release/install` | none | Updates to the release on offer (202): backed up first, and undone if it fails (V2-TRAIN-05, V2-TRAIN-06). `UPDATE_NONE` when nothing newer is on offer, `UPDATE_PRINTING` while a printer prints. |
| `GET /orcaslicer/shares` | none | With a desktop for each person: the hub's shared folders and those with files here, each with `slug`, `name`, `deleting` (marked for removal on the hub, or no longer listed), `known` (listed by the hub) and `files` (a volume here), and `error` when the hub could not be asked (V2-ORCA-12). |
| `POST /orcaslicer/shares/{slug}/remove` | `{"name": "Old jigs"}` | Removes a shared folder's files for good, then tells the hub to forget it. Only a folder the hub marked for removal or no longer lists, and only when `name` is its name. Answers with the list again (V2-ORCA-12). |
| `POST /auth/password-link` | none | A one-time link to the hub's own page where the owner chooses the password of their login, made by the hub, `{"link": "https://hub.example.org/account/password/...", "expires_in_minutes": 30}`. The installer never sees the password and never keeps the link. Refused with `AUTH_LINK_NOT_YET` before the hub is set up (V1-AUTH-06, round 29). |

## Long answers

Checking a backup, restoring one, changing where backups go and following or taking over a hub can take many minutes.
After 20 seconds the answer starts, with status 200 and blank lines that mean nothing in JSON, so that no browser or
proxy gives up on it; the result follows. A refusal that comes that late is `{"failed": {...}}`, with the same entry as
below (V1-BACK-13).

## Errors

A refused call answers `400` (or `422` for a malformed body, `404` for a path that does not exist, `405`
for the wrong method, and `500` for an unexpected problem) with a catalogue entry, never free text
(V1-DOC-02):

```json
{"error": {"code": "PRE_BLOCKED", "message": "...", "check": ["..."], "detail": "..."}}
```

A step that runs but does not pass is not an error: the call succeeds and the step's `result` carries
the failure.
