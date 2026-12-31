# Running the manager

The manager is the installer and control plane. It runs as one container on the machine that will host
OpenPrintHQ, and pulls everything else it needs (V1-MGR-01, invariant 8).

## Start it

The machine needs Linux and Docker with its Compose plugin. If `docker compose version` does not answer, follow
[Docker's instructions](https://docs.docker.com/engine/install/) for your system first. The installer checks
the rest itself, before it changes anything. A guide in plain steps, from an empty machine to a working hub, is
[Install OpenPrintHQ](https://github.com/norjms/openprinthq/blob/main/docs/guide-install.md).

```sh
docker run -d --name artisanhub-manager --restart unless-stopped \
  -p 18367:18367 \
  -v artisanhub-manager:/data \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -e AHI_HOST_COMPOSE_VERSION="$(docker compose version --short)" \
  -e AHI_HOST_ADDRESS="$(hostname -I | cut -d" " -f1)" \
  ghcr.io/norjms/openprinthq-installer:latest
```

The manager serves the installer's screens itself, on the same port as its API (V1-UI-05). There is
nothing else to start.

## Sign in

The manager can change everything on this machine, so its screens and API need its own sign-in
(V1-MGR-06). There is no account to create: on its first start the manager makes its own service account,
`installer`. Every time it starts while no browser is signed in, it writes a new one-time sign-in link to
its log (once a browser is signed in, it writes none):

```sh
docker logs artisanhub-manager 2>&1 | grep "Sign in" | tail -1
```

```text
Sign in to the installer: open http://192.0.2.20:18367/manage/signin#... (the link works once, within 24 hours)
```

The address is the one the start command passed in `AHI_HOST_ADDRESS`. A manager started without it prints
`<this machine>` instead: replace that with this computer's name or address on your network. Open the link in
a browser. That browser is then signed in for 30 days, renewed while it is used. Only the newest link works:
the log keeps the lines of earlier starts, but each new link cancels the ones before it, which is why the
command above takes the last line. Each link works once, within 24 hours.

These commands run on the host, inside the running manager's container (V1-MGR-07):

| What | With the published image (compiled, as above) | With an image built from source (`backend/Dockerfile`) |
|---|---|---|
| A new sign-in link | `docker exec artisanhub-manager /app/artisanhub-manager signin-link` | `docker exec artisanhub-manager python -m manager signin-link` |
| A new API token for scripts, shown once; the previous one stops working | `docker exec artisanhub-manager /app/artisanhub-manager api-token` | `docker exec artisanhub-manager python -m manager api-token` |
| Sign every browser out, and cancel links not used yet | `docker exec artisanhub-manager /app/artisanhub-manager signout-all` | `docker exec artisanhub-manager python -m manager signout-all` |

Scripts send the token as `Authorization: Bearer <token>`. In the screens, Sign out in the left rail
signs that browser out. The sign-in does not change where the port may be reached from: it is still for
your own network only, as below. The cookie is not marked Secure, because the manager is served over plain
HTTP on your network.

- **`artisanhub-manager:/data`** is the manager's data volume: the interview's progress, the plan, the
  apply journal and the secret store. Keep it; it is what lets the manager pick up where it left off after
  a restart, and it is what the backups are made from.
- **The Docker socket** is how the manager starts and stops the other components. Only the manager has it;
  the hub, its worker and its database never do (invariant 5).
- **`AHI_HOST_COMPOSE_VERSION`** tells the manager which Docker Compose the host has, which it cannot see
  from inside its container. Preflight checks it against the supported floor (decision 83).
- **`AHI_HOST_ADDRESS`** is this machine's address on your network, which the manager cannot see from inside
  its container either. It goes into the sign-in link, so the link opens as printed. `hostname -I` gives the
  first address; if browsers reach this machine by another address or name, put that instead.
- **Port 18367** is for your own network only. Never publish it through a public reverse proxy
  (invariant 5, decision 74). To keep it on this machine alone, use `-p 127.0.0.1:18367:18367`.

The published image is `ghcr.io/norjms/openprinthq-installer`, built from `backend/Dockerfile.compiled`. Each
build is tagged `sha-<commit>`, and the newest is also tagged `latest`. To stay on one build, start it with
its `sha-` tag instead of `latest`.

## What it keeps

| File in `/data` | What | Readable by |
|---|---|---|
| `interview.json` | Answers, check and step results, and the plan once built. No secrets. | the manager |
| `apply.json` | The apply journal: each phase, when it started and finished, and any error. | the manager |
| `secrets.json` | Generated passwords, the hub's setup token and the installer's hub API key. | the manager only (0600) |
| `updates.json` | The release trains as last read, and the updates installed. | the manager |
| `update/` | An update in progress, and what going back from it needs, copies of the databases among it. | the manager only |
| `signin.json` | The installer's service account: hashes of its sign-in links, sessions and API token, never the values. | the manager only (0600) |

Each file is replaced whole on every change, so a crash leaves the previous version, never half a file.

## Restarting

Restarting the manager container is always safe. The interview resumes where it was (V1-MGR-02). An
installation that was running when the manager stopped resumes on its own as soon as the manager starts,
skipping every phase already finished (V1-MGR-05). The hub's one-time setup is never attempted twice.

## Upgrading

The hub's Settings, Updates page does this: it shows the newest version on your release train, installs it when you
press Update now, or on its own when automatic updates are on, and puts the version before back if anything fails
([release-trains.md](release-trains.md)).

By hand: remove the manager container and start it again with the command above and the new image. Keep the
`artisanhub-manager` volume: everything the manager knows is in it.

```sh
docker rm -f artisanhub-manager
```

A new container is not on the installation's private network at first. The manager joins it again by
itself as it starts, so it can reach the hub, Authelia, LLDAP and the databases as before. Then apply the new build
from the summary, Update.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `AHI_DATA_DIR` | `/data` | Where the manager keeps its files. |
| `AHI_PORT` | `18367` | The port the manager listens on inside its container. |
| `AHI_BIND` | `0.0.0.0` | The address it listens on inside its container. |
| `AHI_HOST_COMPOSE_VERSION` | none | The host's Compose version, for preflight. |
| `AHI_HOST_ADDRESS` | none | This machine's address or name on your network, for the sign-in link. Without it the link says `<this machine>`. |
| `AHI_SELF_CONTAINER` | the container's own ID | The container to join to the stack network. |
| `AHI_RESUME_APPLY` | `1` | Set to `0` to stop an interrupted installation resuming on start. |
| `AHI_ACME_SERVER` | Let's Encrypt | Another ACME server for the managed proxy's public certificates. |
| `AHI_ACME_SERVER_TLS_VERIFY` | `true` | Set to `false` only for a test ACME server with its own certificate. |
| `AHI_ACME_EMAIL` | none | The contact address the ACME server is given, required by some, such as ZeroSSL. |
| `AHI_BACKUP_HOUR` | `3` | The hour after which the nightly backup runs, in the manager's time zone. |
| `AHI_BACKUP_SCHEDULE` | `1` | Set to `0` to stop nightly backups; backups can still be started by hand. |
| `AHI_LICENSE_URL` | the agreement in `norjms/openprinthq-legal` on GitHub | Where the license agreement in force is read, at most hourly; `off` for the copy shipped with the build only. |
| `AHI_LICENSE_RECORD_URL` | set in the published image | The record service each acceptance of the agreement is sent to, with the installation's fingerprint. The published image is built with ours; unset, nothing can be accepted. The agreement can be accepted only while the service answers with a receipt signed with our key. |
| `AHI_UI_DIR` | `/app/ui` in the image | The built installer screens. Set in the image. Unset means the API only. |
| `AHI_DESKTOP_GPU` | none | `nvidia` gives every OrcaSlicer desktop the host's NVIDIA card, for drawing and for encoding the picture. The host needs NVIDIA's driver 595.80 or newer (from NVIDIA's own installer) and the NVIDIA container toolkit configured for Docker (`nvidia-ctk runtime configure --runtime=docker`). Desktops already running get it at their next start; the shared one at the next apply. |
| `AHI_UPDATE_CHECK` | `04:30 America/Chicago` | When the release trains are read each day: a time and a time zone. |
| `AHI_UPDATE_WINDOW` | `04:30-08:00` | The hours automatic updates are installed in, on the owner's clock. |
| `AHI_UPDATES` | `1` | Set to `0` to leave the release trains alone: nothing is read, offered or installed. |
| `AHI_RELEASES_URL` | the `release-trains` branch | Where the trains' records are read, for trying an update with records of your own. |
| `AHI_RELEASES_IMAGE` | `ghcr.io/norjms/openprinthq-installer` | The one image a record may name. |
| `AHI_RELEASE_NUMBER`, `AHI_RELEASE_VERSION` | set in the published image | Which release this is. |
| `TZ` | the hub's time zone, else `UTC` | The manager's time zone, for the nightly backup's hour and automatic updates. Without it, the time zone of the hub's alert rules is used once the hub runs. |
