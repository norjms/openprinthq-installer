# Release trains and updates

How a version of OpenPrintHQ reaches an installation (V2-TRAIN-01 to V2-TRAIN-08). The owner's side, choosing a train
and turning automatic updates on or off, is the hub's Settings, Updates page (norjms/openprinthq, `docs/updates.md`).

## A release

One build of this installer is one release: `backend/manager/components.py` pins every other part by digest, so the
installer's image names the whole product. Its number is the count of commits on `main` at its commit, and its version
is the UTC date it was built with that number, `2026.12.22-153`. Numbers order releases on every train. The image
carries both (`AHI_RELEASE_NUMBER` and `AHI_RELEASE_VERSION`, build arguments of `backend/Dockerfile.compiled`); a build
by hand has neither, and is never updated without its owner's press.

## The trains

The hub answers which train is followed. While its owner has not chosen one, that is Stable, or Beta as long as nothing
at all has been published on Stable, so that a new installation gets updates from the first day.

| Train | Moves when |
|---|---|
| `nightly` | The daily run built something new, and every build and test passed. |
| `beta` | A version is asked for, and every build and test passed. |
| `stable` | A beta is promoted, on command only. Until the first one, it is empty. |

A train is one file on this repository's `release-trains` branch, `<train>.json`, read from
`https://raw.githubusercontent.com/norjms/openprinthq-installer/release-trains/<train>.json`. Moving it is the last act
of a run whose builds and tests all passed, so a build that fails is never offered. A file that is not there means the
train is empty.

```json
{
  "schema": 1,
  "train": "beta",
  "number": 153,
  "version": "2026.12.22-153",
  "commit": "<40 hex, this repository>",
  "built_at": "2026-12-22T15:10:00+00:00",
  "published_at": "2026-12-22T15:55:00+00:00",
  "installer": "ghcr.io/norjms/openprinthq-installer:sha-<7>@sha256:<64 hex>",
  "parts": {"hub": "ghcr.io/norjms/openprinthq:sha-<7>@sha256:<64 hex>"},
  "changes": ["Hub: release trains and automatic updates"]
}
```

- `installer` is the only field an installation acts on. It must be this repository's image, by digest, and the image's
  own number must be the record's.
- `parts` and `changes` are for people. `parts` uses the names `tools/release_train.py` writes. An update reads two of
  them, `spoolman` and `gyroidhub`: those keep a database in a volume, which is copied before the switch unless the
  record says the image stays as it is.
- Keys a reader does not know are ignored. The pipeline adds `apps`, the phone apps' versions; a change to the apps alone
  leaves `number`, `version` and `installer` as they were, so no installation sees an update in it.
- Promotion copies the record: only `train` and `published_at` change, and nothing is built again.
- A bad release is not taken back. A later one with a higher number replaces it.
- The image's `latest` tag, which new installations start from, follows `stable`, and `beta` until there is a stable. A
  nightly never moves it.

`tools/release_train.py` writes, promotes and checks records with the same code that reads them:

```sh
python tools/release_train.py write --train nightly --commit <40 hex> --installer <image@digest> \
  --built-at <UTC time> --change "One line" > nightly.json
python tools/release_train.py promote --train stable beta.json > stable.json
python tools/release_train.py check beta.json
```

## When

| America/Chicago | What |
|---|---|
| 9:00 PM | The daily run starts, when there is new code. |
| 2:00 AM | The latest it can publish. A run not finished by then stops and moves nothing. |
| 3:00 AM | The nightly backup, on the owner's clock. |
| 4:30 AM | Every installation reads the trains (`AHI_UPDATE_CHECK`). |
| 4:30 to 8:00 AM | Automatic updates are installed, on the owner's clock (`AHI_UPDATE_WINDOW`). |

During that window an installation with automatic updates reads the trains again every hour, so a beta published in the
early morning is not left for a day. Check now in the hub reads them at any time.

## An update

1. **Check.** No printer is printing, paused or preparing, and 15 GB are free. An automatic update also needs a farm
   that answers, nobody on a desktop, and backups set up.
2. **Back up.** A full backup, unless one finished in the last 3 hours.
3. **Download** the new installer and check its number.
4. **Switch.** The checks of step 1 again; a copy of every PostgreSQL database and of the manager's files to
   `/data/update`; then a second container, `artisanhub-manager-updater`, made from the image that runs now, stops the
   manager, keeps it as `artisanhub-manager-previous`, and starts the new one with the same volumes, ports and
   settings.
5. **Install.** The new manager looks at the printers once more, then applies what it pins.
6. **Check everything.** Every part runs, and keeps running for a minute; the hub answers with its migrations done; the
   farm has the printers it had.

Turning automatic updates off stops an automatic update up to step 4. From there it finishes or goes back.

If step 5 or 6 fails, the new manager does not start within 5 minutes, or nothing moves for 30, the updater goes back:
the new manager is removed, the manager's files are put back, and the previous one starts under its name. It compares
each database with how it looked before the update. One whose tables or migrations changed is put back from its copy,
and the changed tables are kept in the same database under schemas named `set_aside_...` until the next update; one that
did not change keeps everything written since. It then applies what it pins and checks everything again. The release is
marked as failed here and is not tried again on its own.

A restart of the machine at any point carries on from where it was. `docker logs artisanhub-manager-updater` shows what
the updater did.

Two limits, for whoever makes a release: a change of PostgreSQL's major version cannot be undone this way, and a
migration that rewrites rows without changing any table or recording a version is not noticed, so record one.
