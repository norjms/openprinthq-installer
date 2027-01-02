# Installing OpenPrintHQ by hand

Generated from the OpenPrintHQ installer's own definitions: the same components, settings, order and checks it uses. Follow it to install the open hub without the installer. The example uses `hub.example.org` for the hub, with Authelia at `hub.example.org/authelia`, a hub used at home, and every component run alongside the hub; leave out any component you already run.

## What you are building

| Container | Alias on the network | Image | Volumes | Published ports |
|---|---|---|---|---|
| `artisanhub-database-postgres` | `postgres` | `ghcr.io/norjms/openprinthq-postgres:16.16@sha256:ace5e8cd95e42521828490f1226d745d84a8b441f501b714f6ffafb97985677b` | `artisanhub-database-data` at `/var/lib/postgresql/data` | none |
| `artisanhub-spoolman-spoolman` | `spoolman` | `ghcr.io/norjms/openprinthq-spoolman:0.27.1@sha256:45e1e22340aa53c2030d4775502b5144946efb5fec3a330e74b4110a7a9cbaba` | `artisanhub-spoolman-data` at `/home/app/.local/share/spoolman` | none |
| `artisanhub-directory-lldap` | `lldap` | `ghcr.io/norjms/openprinthq-lldap:0.6.4@sha256:b9de555329cf2fd87f725c977ab14a2174bbe5653407ddd1be74ffc7652899c3` | `artisanhub-directory-data` at `/data` | none |
| `artisanhub-auth-authelia-sessions` | `authelia-sessions` | `valkey/valkey:9.1.5-alpine@sha256:c2047d12bffb8c00e1aafbb2b64322250bc3ca09a3da7e0cb740d678969e94bc` | `artisanhub-auth-sessions` at `/data` | none |
| `artisanhub-auth-authelia` | `authelia` | `ghcr.io/norjms/openprinthq-auth-portal:4.39.28@sha256:80e0824c17f0bd5523aef655acff12421ceb72627355153cd019badd0ac5ab68` | `artisanhub-auth-config` at `/config` | none |
| `artisanhub-openprinthq-openprinthq-slicer` | `openprinthq-slicer` | `ghcr.io/norjms/openprinthq-farm-slicer:2.6.0@sha256:6d2c1854c4f8e23f9c3e2c8c4cbf3baece7b36d8393e41a063ca9fa6ddeec5f4` | `artisanhub-openprinthq-slicer` at `/app/data` | none |
| `artisanhub-openprinthq-openprinthq-engine` | `openprinthq-engine` | `ghcr.io/norjms/openprinthq-engine:sha-2a5b574@sha256:822c0382c7dfc1c5e34822f68001fbe79efd2e432b58a63226f03434142b236c` | `artisanhub-openprinthq-engine-data` at `/app/data`, `artisanhub-openprinthq-engine-logs` at `/app/logs` | none |
| `artisanhub-openprinthq-openprinthq-go2rtc` | `openprinthq-go2rtc` | `alexxit/go2rtc:1.11.0@sha256:9d36e11da12b098efae2342c50f11e4531874762f4b275151ddb23fe8f3e2a81` | `artisanhub-openprinthq-go2rtc` at `/config` | none |
| `artisanhub-openprinthq-openprinthq-control-plane` | `openprinthq-control-plane` | `ghcr.io/norjms/openprinthq-farm-control-plane:sha-4574893@sha256:4e5f64255fd55ae69636d18abd9b300d035455992d978b0ec0ce86fc2ee6fc77` | none | none |
| `artisanhub-openprinthq-openprinthq-web` | `openprinthq-web` | `ghcr.io/norjms/openprinthq-farm-web:sha-4574893@sha256:e7fe947e9f430be159222df3fe464de06c7c82dc70dbf59a7573e9f618acb985` | none | none |
| `artisanhub-openprinthq-openprinthq-router` | `openprinthq-router` | `ghcr.io/norjms/openprinthq-farm-router:sha-0e385f8@sha256:4e8516de3d4d0736a9e6b9d9e98c47bdba1452fa9ad91336032b56a481652a1a` | `artisanhub-openprinthq-router` at `/etc/nginx/templates` | none |
| `artisanhub-link-link-server` | `link-server` | `ghcr.io/norjms/openprinthq-link-server:sha-a8921fa@sha256:72db361d83170f865ca38e6b74e079e657912bc5e7e42aead44f1b01c7506038` | `artisanhub-link-data` at `/data` | none |
| `artisanhub-hub-hub` | `hub` | `ghcr.io/norjms/openprinthq:sha-4574893@sha256:885989377d5b59c7f6ff873df7070747c4e05b7f68c50e28c14ba10b13190efa` | `artisanhub-hub-data` at `/data`, `artisanhub-hub-library` at `/srv/library` | none |
| `artisanhub-hub-hub-worker` | `hub-worker` | `ghcr.io/norjms/openprinthq:sha-4574893@sha256:885989377d5b59c7f6ff873df7070747c4e05b7f68c50e28c14ba10b13190efa` | `artisanhub-hub-data` at `/data`, `artisanhub-hub-library` at `/srv/library` | none |
| `artisanhub-hub-hub-slicer` | `hub-slicer` | `ghcr.io/norjms/openprinthq-farm-slicer:2.6.0@sha256:6d2c1854c4f8e23f9c3e2c8c4cbf3baece7b36d8393e41a063ca9fa6ddeec5f4` | none | none |
| `artisanhub-hub-openscad` | `openscad` | `ghcr.io/norjms/openprinthq-openscad:sha-0e385f8@sha256:e96983cf9a34f351ad174534487a5a0c1701a50667d2473a652ab0aace3f5ab3` | none | none |
| `artisanhub-proxy-caddy` | `caddy` | `ghcr.io/norjms/openprinthq-caddy:sha-944e345@sha256:fe55fb45f4ed6076e6570d92ba4645a662e8770dd7b2e87476ac0857e7fe5790` | `artisanhub-proxy-config` at `/etc/caddy`, `artisanhub-proxy-data` at `/data` | 80, 443 |

## In this order

1. **Generate passwords and keys.** Generate a long random value for every setting below shown as a secret, for example with `openssl rand -base64 36`, and keep them somewhere safe. For a hub used only at home, also make a certificate authority limited to your own domain and a certificate for the hub's name from it, for the proxy. Authelia also needs an RSA key to sign with: `openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048`.
2. **Download the components.** Pull each image by the exact digest in the table, so you run what the installer was tested with.
3. **Create the private network.** Create one private bridge network for the stack, for example `docker network create artisanhub`. Every container joins it under the alias in the table; nothing but the proxy publishes a port.
4. **Start the database.** Start PostgreSQL 16.16 with its volume and wait until it accepts connections. As its superuser, create a role with a password and a database it owns for each of: the hub (hub), Authelia (authelia), LLDAP (lldap), and with OpenPrintHQ Farm, ophq owning both ophq_control and ophq_engine. If you bring your own PostgreSQL for the hub, it must be version 16 or newer: create the hub's role and database there instead; the others stay here.
5. **Start Spoolman.** Start Spoolman with its volume and wait until /api/v1/info answers.
6. **Start the directory of logins (LLDAP) and set up the owner's.** Start LLDAP with the settings below. Signed in to its web page on the stack network as admin, create the groups hub-admins, hub-users, hub-owners, openprinthq-owners, openprinthq-users and orcaslicer-users; the user hub, in lldap_admin, and the user authelia, in lldap_strict_readonly, each with the password you generated; and the owner's user, owner, with the address admin@hub.example.org, in hub-admins and hub-users (and openprinthq-owners with OpenPrintHQ Farm).
7. **Start Authelia, the hub's sign-in.** Put the configuration below in Authelia's volume as configuration.yml, with your secrets in place of the placeholders, and start Authelia. Wait until /api/health under its path answers. The hub signs people in through it; the first person in hub-admins to sign in becomes the hub's owner. Its "Forgot your password?" opens the hub's own reset page, /account/password, which emails a one-time link when the hub's mail is set up; Authelia's own reset stays off.
8. **Start OpenPrintHQ Farm and set up its owner.** Only when OpenPrintHQ Farm is the farm and you want it installed too, at `https://hub.example.org/apps/farm`. Put the router configuration below in the router's template volume, then start the farm's containers. Make its owner by sending `POST /api/instance/claim` to the control-plane on the stack network with the headers `X-ophq-gateway` (the gateway secret) and `X-authentik-email` (the owner's address), and an API key for the hub with `POST /api/api-keys` and the scope control. Load the farm's printer catalog, `farm/db/control-framework/ctl_framework.sql` in norjms/openprinthq, into the `ophq_engine` database as the farm's role (`psql -f`): Add a printer lists its models. Load it again after each update of the farm.
9. **Start OpenPrintHQ Link for printers on other networks.** With the farm, start the Link server, `ghcr.io/norjms/openprinthq-link-server`, with a volume at /data, `LINK_ADMIN_TOKEN` set to a token you generated, and NET_ADMIN as its only capability. Send /link of the hub's name to its port 8080, whole. Then, in each of the farm's engine, go2rtc and control-plane containers, as root: `ip route replace 198.18.0.0/15 via <the Link server's address>`, again whenever one restarts. Wait until its API answers /healthz on port 7001.
10. **Start the desktop apps in the browser.** Only if you want OrcaSlicer in your browser, on an amd64 machine: start `ghcr.io/norjms/openprinthq-orcaslicer` (linuxserver.io's OrcaSlicer image in OpenPrintHQ's look), at the same OrcaSlicer version as the farm's slicing service, with `SUBFOLDER=/apps/orcaslicer/`, `HARDEN_DESKTOP=true`, `DASHBOARD=artisanhub-dashboard`, 1 GB of shared memory and a volume at /config. Set `SELKIES_FILE_TRANSFERS=upload,download` and `SELKIES_UI_SIDEBAR_SHOW_FILES=true` so people can upload models from their computer and download what they make (with `HARDEN_DESKTOP` the image turns that off unless you set them; the hub's Settings has the other choices). It has no sign-in of its own: have your proxy ask Authelia (forward-auth at /authelia/api/authz/forward-auth) before it, send /apps/orcaslicer to it whole, and never publish its port. Authelia lets in hub-admins and openprinthq-owners there, and who is in both orcaslicer-users and hub-users; give the hub `HUB_ORCASLICER_GROUP=orcaslicer-users` so its owner can add people to that group from People. Anyone using it is inside it, so put it on a Docker network of its own, created with `--internal` (no route to the internet), never on the stack network, and set `SELKIES_MODE=websockets` and `SELKIES_ENABLE_DUAL_MODE=false` (the picture then needs only the websocket your proxy forwards). Join only your proxy to that network as well, with the hub's name as its alias there. Have the proxy refuse requests from that network's subnet (`docker network inspect`) on the hub's name, all but /apps/farm/printhost/, and serve /apps/farm/printhost/ to that subnet alone over plain HTTP on a port of its own that you never publish (the installer uses 8480); give the farm's control-plane that address as `OPHQ_ORCASLICER_PRINTHOST_URL`, such as `http://<hub name>:8480/apps/farm/printhost`.
11. **Start the hub and wait for it to be ready.** Start the hub and its worker with the settings below and wait until /healthz reports ready.
12. **Set up the hub: workspace, print farm and installer key.** Open the hub. With no one set up yet it asks for the setup token you generated and the shop's name, and records OpenPrintHQ Farm as its print farm. The hub's setup API, POST /api/setup/v1/initialize, does the same.
13. **Start the model library and wait for it to be ready.** Start the model library, `ghcr.io/norjms/gyroidhub`, with the hub's library volume mounted read-only at /library, a volume at /app/data and `AHI_BASE_PATH=/apps/models`. Give it a client of its own at Authelia (redirect `/apps/models/api/auth/oidc/callback` under the hub's name) and the `AHI_SETTING_OIDC_*` settings for it, have your proxy ask Authelia (forward-auth at /authelia/api/authz/forward-auth, passing Remote-User on) before it, and send /apps/models to it whole. Authelia lets in hub-admins and hub-users there. Wait until /apps/models/healthz answers.
14. **Start Laser Crafting's tools (OpenPrintHQ Laser).** Only with Laser Crafting: start OpenPrintHQ Laser, `ghcr.io/norjms/openprinthq-laser`, with no volume. It has no sign-in of its own: have your proxy ask Authelia (forward-auth at /authelia/api/authz/forward-auth) before it, send /apps/laser to it whole on port 80, and never publish its port. Authelia lets in hub-admins and hub-users there. Turn Laser Crafting on in the hub (Settings, Crafts). Wait until /apps/laser/healthz answers.
15. **Connect the hub to the other components.** In the hub's settings, connect Spoolman at its address on the stack network and test it. With OpenPrintHQ Farm installed, connect it too as OpenPrintHQ Farm: address `http://openprinthq-router:80/apps/farm`, public address `https://hub.example.org/apps/farm`, use as farm on, and the API key; then test it.
16. **Create the DNS records at Cloudflare.** For names reached from the internet, add an A record for each pointing at your home's public address: the hub's not proxied by Cloudflare, since uploads never go through it, and a store's proxied. With Cloudflare, an API token that may edit DNS lets the proxy prove each name by a DNS record instead of on port 80.
17. **Start the reverse proxy (Caddy) with the installation's names.** Put the Caddyfile below in Caddy's config volume, with the certificate files beside it for a hub used at home, and start Caddy, publishing ports 80 and 443 only. It sends the hub's name to the hub, the path /authelia to Authelia, /apps/models to the model library and, with OpenPrintHQ Farm, /apps/farm to the farm's router, each whole, and allows uploads of any size. It also sends /manage to the installer on the stack network, port 18367, after asking Authelia (hub-admins, and whoever is in both hub-owners and hub-users), with the header X-Ahi-Manage set to a secret you generated and gave the installer.
18. **Check each name through the proxy, with its certificate.** Open the hub's /healthz and Authelia's /api/health at the hub's name, through the proxy, and check each name's certificate: from Let's Encrypt for a name used away from home, or from your own authority for one used at home.
19. **Set up the store and connect it to the hub.** For a store of your own: run MariaDB and WordPress on the same network, route the store's own name to WordPress on port 80 with its certificate, then with WP-CLI install WordPress at that name, install WooCommerce 11.2.2, set the store's country, currency, units and taxes, turn on pretty permalinks, and put the hub's connector in wp-content/mu-plugins. In WooCommerce make a Read/Write REST key and order.created and order.updated webhooks to the hub's /hooks/woo with a secret, then give the hub the store's address, the key, the secret and the webhook secret in its settings. For a store you already run, do only the last two.
20. **Connect the store through Cloudflare Tunnel.** For a store behind a router that cannot forward ports: make a Cloudflare Tunnel, give it a public hostname for the store's name with the service http://store-wordpress:80, and run cloudflared with the tunnel's token on the same network.

## Settings for each container

### `artisanhub-database-postgres`

Command: `postgres -c shared_buffers=32MB -c effective_cache_size=128MB -c work_mem=2MB -c maintenance_work_mem=32MB -c max_connections=100 -c wal_buffers=1MB -c max_wal_size=256MB`

| Setting | Value |
|---|---|
| `POSTGRES_DB` | `postgres` |
| `POSTGRES_USER` | `postgres` |
| `POSTGRES_PASSWORD` | <secret: database.admin_password> |

### `artisanhub-spoolman-spoolman`

No settings.

### `artisanhub-directory-lldap`

| Setting | Value |
|---|---|
| `LLDAP_HTTP_HOST` | `0.0.0.0` |
| `LLDAP_HTTP_URL` | `http://lldap:17170` |
| `LLDAP_LDAP_BASE_DN` | `dc=artisanhub,dc=local` |
| `LLDAP_LDAP_HOST` | `0.0.0.0` |
| `TZ` | `Etc/UTC` |
| `LLDAP_DATABASE_URL` | postgres://lldap:%3Csecret%3A%20directory.db_password%3E@postgres:5432/lldap |
| `LLDAP_JWT_SECRET` | <secret: directory.jwt_secret> |
| `LLDAP_KEY_SEED` | <secret: directory.key_seed> |
| `LLDAP_LDAP_USER_PASS` | <secret: directory.admin_password> |

### `artisanhub-auth-authelia-sessions`

Command: `sh -c exec docker-entrypoint.sh valkey-server --appendonly yes --save "" --requirepass "$AHI_SESSIONS_PASSWORD"`

| Setting | Value |
|---|---|
| `AHI_SESSIONS_PASSWORD` | <secret: auth.sessions_password> |

### `artisanhub-auth-authelia`

| Setting | Value |
|---|---|
| `TZ` | `Etc/UTC` |
| `X_AUTHELIA_CONFIG` | `/config/configuration.yml` |
| `AHI_AUTHELIA_CONF` | ea91fb4deb53074d |

### `artisanhub-openprinthq-openprinthq-slicer`

| Setting | Value |
|---|---|
| `PORT` | `3000` |

### `artisanhub-openprinthq-openprinthq-engine`

| Setting | Value |
|---|---|
| `GO2RTC_URL` | `http://openprinthq-go2rtc:1984` |
| `PORT` | `8000` |
| `SLICER_API_URL` | `http://openprinthq-slicer:3000` |
| `TZ` | `Etc/UTC` |
| `DATABASE_URL` | postgresql+asyncpg://ophq:<secret: openprinthq.db_password>@postgres:5432/ophq_engine |

### `artisanhub-openprinthq-openprinthq-go2rtc`

No settings.

### `artisanhub-openprinthq-openprinthq-control-plane`

| Setting | Value |
|---|---|
| `OPHQ_ENGINE_URL` | `http://openprinthq-engine:8000` |
| `OPHQ_GO2RTC_URL` | `http://openprinthq-go2rtc:1984` |
| `OPHQ_LINK_URL` | `http://link-server:7001` |
| `OPHQ_OWNER_GROUP` | `openprinthq-owners` |
| `OPHQ_PUBLIC_URL` | `https://hub.example.org/apps/farm` |
| `OPHQ_SLICER_URL` | `http://openprinthq-slicer:3000` |
| `OPHQ_SPOOLMAN_URL` | `http://spoolman:8000` |
| `OPHQ_TEAM_MODE` | `1` |
| `OPHQ_TZ` | `Etc/UTC` |
| `OPHQ_USER_GROUP` | `openprinthq-users` |
| `PORT` | `8080` |
| `DATABASE_URL` | postgresql://ophq:<secret: openprinthq.db_password>@postgres:5432/ophq_control |
| `OPHQ_GATEWAY_SECRET` | <secret: openprinthq.gateway_secret> |
| `OPHQ_LINK_TOKEN` | <secret: link.status_token> |
| `SESSION_SECRET` | <secret: openprinthq.session_secret> |

### `artisanhub-openprinthq-openprinthq-web`

| Setting | Value |
|---|---|
| `NODE_ENV` | `production` |

### `artisanhub-openprinthq-openprinthq-router`

| Setting | Value |
|---|---|
| `OPHQ_ROUTER_CONF` | `722798061da4222e` |
| `OPHQ_GATEWAY_SECRET` | <secret: openprinthq.gateway_secret> |

### `artisanhub-link-link-server`

| Setting | Value |
|---|---|
| `LINK_PREFIX` | `198.18.0.0/15` |
| `LINK_ADMIN_TOKEN` | <secret: link.admin_token> |
| `LINK_STATUS_TOKEN` | <secret: link.status_token> |

### `artisanhub-hub-hub`

| Setting | Value |
|---|---|
| `HUB_ADMIN_GROUP` | `hub-admins` |
| `HUB_ANDROID_APK_DIR` | `/data/phone-app` |
| `HUB_ANDROID_CERT_SHA256` | `30:E9:F0:B4:17:2C:98:D7:84:8C:91:E7:1F:2C:DB:D3:4E:39:05:95:A6:54:4E:25:9F:64:70:43:F0:2C:72:F1` |
| `HUB_APP_ID` | `com.openprinthq.app` |
| `HUB_INTERNAL_URL` | `http://hub:8080` |
| `HUB_LDAP_BASE_DN` | `dc=artisanhub,dc=local` |
| `HUB_LDAP_URL` | `ldap://lldap:3890` |
| `HUB_LLDAP_GROUP` | `hub-users` |
| `HUB_LLDAP_URL` | `http://lldap:17170` |
| `HUB_LLDAP_USER` | `hub` |
| `HUB_MODELS_URL` | `https://hub.example.org/apps/models/` |
| `HUB_OIDC_CLIENT_ID` | `artisanhub` |
| `HUB_OIDC_ISSUER` | `https://hub.example.org/authelia` |
| `HUB_OIDC_LOGOUT_URL` | `https://hub.example.org/authelia/logout?rd=https://hub.example.org/` |
| `HUB_OWNERS_GROUP` | `hub-owners` |
| `HUB_PUBLIC_URL` | `https://hub.example.org` |
| `HUB_PUSH_RELAY_URL` | `https://push.openprinthq.com` |
| `HUB_SIGNIN_URL` | `http://authelia:9091/authelia` |
| `HUB_SLICER_URL` | `http://hub-slicer:8090` |
| `HUB_USER_GROUPS` | `hub-users` |
| `HUB_CONNECTION_KEY_OLD` | <secret: hub.connection_key_old> |
| `HUB_DATABASE_URL` | postgresql://hub:<secret: database.password>@postgres:5432/hub |
| `HUB_LLDAP_PASSWORD` | <secret: directory.hub_password> |
| `HUB_OIDC_CA_PEM` | <your certificate authority's certificate, in PEM> |
| `HUB_OIDC_CLIENT_SECRET` | <secret: auth.client_secret> |
| `HUB_SESSION_SECRET` | <secret: hub.session_secret> |
| `HUB_SETUP_TOKEN` | <secret: hub.setup_token> |
| `HUB_SLICER_TOKEN` | <secret: hub.slicer_token> |

### `artisanhub-hub-hub-worker`

Command: `python -m app.worker`

| Setting | Value |
|---|---|
| `HUB_ADMIN_GROUP` | `hub-admins` |
| `HUB_ANDROID_APK_DIR` | `/data/phone-app` |
| `HUB_ANDROID_CERT_SHA256` | `30:E9:F0:B4:17:2C:98:D7:84:8C:91:E7:1F:2C:DB:D3:4E:39:05:95:A6:54:4E:25:9F:64:70:43:F0:2C:72:F1` |
| `HUB_APP_ID` | `com.openprinthq.app` |
| `HUB_INTERNAL_URL` | `http://hub:8080` |
| `HUB_LDAP_BASE_DN` | `dc=artisanhub,dc=local` |
| `HUB_LDAP_URL` | `ldap://lldap:3890` |
| `HUB_LLDAP_GROUP` | `hub-users` |
| `HUB_LLDAP_URL` | `http://lldap:17170` |
| `HUB_LLDAP_USER` | `hub` |
| `HUB_MODELS_URL` | `https://hub.example.org/apps/models/` |
| `HUB_OIDC_CLIENT_ID` | `artisanhub` |
| `HUB_OIDC_ISSUER` | `https://hub.example.org/authelia` |
| `HUB_OIDC_LOGOUT_URL` | `https://hub.example.org/authelia/logout?rd=https://hub.example.org/` |
| `HUB_OWNERS_GROUP` | `hub-owners` |
| `HUB_PUBLIC_URL` | `https://hub.example.org` |
| `HUB_PUSH_RELAY_URL` | `https://push.openprinthq.com` |
| `HUB_SIGNIN_URL` | `http://authelia:9091/authelia` |
| `HUB_SLICER_URL` | `http://hub-slicer:8090` |
| `HUB_USER_GROUPS` | `hub-users` |
| `HUB_CONNECTION_KEY_OLD` | <secret: hub.connection_key_old> |
| `HUB_DATABASE_URL` | postgresql://hub:<secret: database.password>@postgres:5432/hub |
| `HUB_LLDAP_PASSWORD` | <secret: directory.hub_password> |
| `HUB_OIDC_CA_PEM` | <your certificate authority's certificate, in PEM> |
| `HUB_OIDC_CLIENT_SECRET` | <secret: auth.client_secret> |
| `HUB_SESSION_SECRET` | <secret: hub.session_secret> |
| `HUB_SETUP_TOKEN` | <secret: hub.setup_token> |
| `HUB_SLICER_TOKEN` | <secret: hub.slicer_token> |

### `artisanhub-hub-hub-slicer`

Command: `/opt/venv/bin/uvicorn hub.main:app --app-dir /srv --host 0.0.0.0 --port 8090`

| Setting | Value |
|---|---|
| `PORT` | `8090` |
| `SLICER_TOKEN` | <secret: hub.slicer_token> |

### `artisanhub-hub-openscad`

No settings.

### `artisanhub-proxy-caddy`

| Setting | Value |
|---|---|
| `TZ` | `Etc/UTC` |
| `AHI_CADDY_CONF` | b35c11b8c271fc6e |
| `AHI_MANAGE_SECRET` | <secret: manage.proxy_secret> |

## OpenPrintHQ Farm's router configuration

Put this in the router's template volume as `default.conf.template`. nginx fills in the gateway secret from the router's settings when it starts. It sends everyone through Authelia's forward-auth, except requests that carry a farm API key and print-host uploads, which OpenPrintHQ Farm checks itself.

```nginx
# OpenPrintHQ Farm at https://hub.example.org/apps/farm, generated by the OpenPrintHQ installer for example.
# People sign in through Authelia's forward-auth here; the proxy in front only forwards.

map $http_upgrade $connection_upgrade {
    default upgrade;
    "" "";
}

# A request carrying a farm API key is judged by the key alone.
map $http_authorization $ophq_bearer {
    default 0;
    "~*^Bearer ophqk_" 1;
}
map $http_x_api_key $ophq_header {
    default 0;
    "~^ophqk_" 1;
}
map "$ophq_bearer$ophq_header" $ophq_key {
    default 1;
    "00" 0;
}

# A page or an answer that does not say how long it may be kept is not kept.
map "$upstream_http_cache_control|$upstream_http_content_type" $ophq_not_kept {
    default "";
    "~*^\|(text/html|application/json)" no-store;
}

server {
    listen 80;
    server_name _;
    # Model and plate uploads reach the farm whole.
    client_max_body_size 0;
    # TLS ends at the proxy in front, so a redirect stays relative rather than naming http://.
    absolute_redirect off;
    resolver 127.0.0.11 valid=10s ipv6=off;
    # A page answers with a Link header that lists every module it preloads, which can pass
    # the default 4 KB header buffer of nginx and turn the page into a 502.
    proxy_buffer_size 16k;
    proxy_buffers 8 16k;
    proxy_busy_buffers_size 32k;

    location = /__authelia {
        internal;
        set $authelia http://authelia:9091/authelia/api/authz/auth-request;
        proxy_pass $authelia;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_set_header X-Original-Method $request_method;
        proxy_set_header X-Original-URL https://$host$request_uri;
        proxy_set_header X-Forwarded-For $remote_addr;
    }

    location @signin {
        internal;
        return 302 https://$host/authelia/?rd=https://$host$request_uri;
    }

    location @denied {
        internal;
        return 302 https://$host/authelia/denied?app=the%20print%20farm;
    }

    # For the installer's check: through here to Authelia, which answers without a sign-in.
    location = /apps/farm/__auth_ping {
        set $authelia_ping http://authelia:9091/authelia/api/health;
        proxy_pass $authelia_ping;
    }

    # Only ever called between the farm's own containers.
    location /apps/farm/api/internal/ {
        return 404;
    }

    # Dashboards and the browser extension carry a token of their own, which the farm checks.
    location ~ ^/apps/farm/api/pub/(summary|metrics|v1/.+)$ {
        proxy_set_header X-authentik-email "";
        proxy_set_header X-authentik-name "";
        proxy_set_header X-authentik-username "";
        proxy_set_header X-authentik-groups "";
        proxy_set_header X-ophq-gateway "";
        proxy_set_header X-ophq-signin-since "";
        set $ophq_control_pub http://openprinthq-control-plane:8080;
        rewrite ^/apps/farm(/.*)$ $1 break;
        proxy_pass $ophq_control_pub;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_request_buffering off;
        proxy_read_timeout 900s;
    }

    location /apps/farm/api/ {
        if ($ophq_key) {
            rewrite ^/apps/farm(/.*)$ /__ophq_key$1 last;
        }
        auth_request /__authelia;
        error_page 401 = @signin;
        auth_request_set $ah_email $upstream_http_remote_email;
        auth_request_set $ah_name $upstream_http_remote_name;
        auth_request_set $ah_username $upstream_http_remote_user;
        auth_request_set $ah_groups $upstream_http_remote_groups;
        proxy_set_header X-authentik-email $ah_email;
        proxy_set_header X-authentik-name $ah_name;
        proxy_set_header X-authentik-username $ah_username;
        proxy_set_header X-authentik-groups $ah_groups;
        proxy_set_header X-ophq-gateway ${OPHQ_GATEWAY_SECRET};
        auth_request_set $ah_since $upstream_http_remote_session_since;
        proxy_set_header X-ophq-signin-since $ah_since;
        add_header Cache-Control $ophq_not_kept always;
        set $ophq_control http://openprinthq-control-plane:8080;
        rewrite ^/apps/farm(/.*)$ $1 break;
        proxy_pass $ophq_control;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_request_buffering off;
        proxy_read_timeout 900s;
    }

    location /__ophq_key/ {
        internal;
        set $ophq_control_key http://openprinthq-control-plane:8080;
        rewrite ^/__ophq_key(/.*)$ $1 break;
        proxy_pass $ophq_control_key;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_request_buffering off;
        proxy_read_timeout 900s;
        proxy_set_header X-authentik-email "";
        proxy_set_header X-authentik-name "";
        proxy_set_header X-authentik-username "";
        proxy_set_header X-authentik-groups "";
        proxy_set_header X-ophq-gateway "";
        proxy_set_header X-ophq-signin-since "";
    }

    # Print-host uploads carry their own token, which the farm checks.
    location /apps/farm/printhost/ {
        proxy_set_header X-authentik-email "";
        proxy_set_header X-authentik-name "";
        proxy_set_header X-authentik-username "";
        proxy_set_header X-authentik-groups "";
        proxy_set_header X-ophq-gateway "";
        proxy_set_header X-ophq-signin-since "";
        set $ophq_control_ph http://openprinthq-control-plane:8080;
        rewrite ^/apps/farm(/.*)$ $1 break;
        proxy_pass $ophq_control_ph;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_request_buffering off;
        proxy_read_timeout 900s;
    }

    location = /apps/farm {
        return 301 /apps/farm/;
    }

    location /apps/farm/ {
        auth_request /__authelia;
        error_page 401 = @signin;
        auth_request_set $ah_email $upstream_http_remote_email;
        auth_request_set $ah_name $upstream_http_remote_name;
        auth_request_set $ah_username $upstream_http_remote_user;
        auth_request_set $ah_groups $upstream_http_remote_groups;
        proxy_set_header X-authentik-email $ah_email;
        proxy_set_header X-authentik-name $ah_name;
        proxy_set_header X-authentik-username $ah_username;
        proxy_set_header X-authentik-groups $ah_groups;
        proxy_set_header X-ophq-gateway ${OPHQ_GATEWAY_SECRET};
        auth_request_set $ah_since $upstream_http_remote_session_since;
        proxy_set_header X-ophq-signin-since $ah_since;
        add_header Cache-Control $ophq_not_kept always;
        error_page 403 = @denied;
        set $ophq_web http://openprinthq-web:3000;
        proxy_pass $ophq_web;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_request_buffering off;
        proxy_read_timeout 900s;
    }

    # Everything else on the hub's name is the hub's, and never sent here.
    location / {
        return 404;
    }
}
```

## Authelia's configuration

Put this in Authelia's volume as `configuration.yml`, with your secrets in place of the placeholders.

```yaml
# Authelia for example, written by the installer. Changes here are replaced.
theme: auto
server:
  address: "tcp://:9091/authelia"
  asset_path: "/config/assets"
  buffers:
    read: 32768
    write: 32768
log:
  level: info
telemetry:
  metrics:
    enabled: false
identity_validation:
  reset_password:
    jwt_secret: "<secret: auth.reset_secret>"
authentication_backend:
  password_reset:
    disable: false
    custom_url: "https://hub.example.org/account/password"
  password_change:
    disable: true
  refresh_interval: 1m
  ldap:
    implementation: lldap
    address: "ldap://lldap:3890"
    base_dn: "dc=artisanhub,dc=local"
    user: "uid=authelia,ou=people,dc=artisanhub,dc=local"
    password: "<secret: auth.ldap_password>"
access_control:
  default_policy: deny
  rules:
    - domain: "hub.example.org"
      resources:
        - "^/apps/farm([/?].*)?$"
      subject:
        - "group:hub-admins"
        - "group:hub-users"
        - "group:openprinthq-owners"
      policy: one_factor
    - domain: "hub.example.org"
      resources:
        - "^/apps/models([/?].*)?$"
      subject:
        - "group:hub-admins"
        - "group:hub-users"
      policy: one_factor
    - domain: "hub.example.org"
      resources:
        - "^/auth/session$"
      policy: one_factor
    - domain: "hub.example.org"
      resources:
        - "^/manage([/?].*)?$"
      subject:
        - "group:hub-admins"
        - ["group:hub-owners", "group:hub-users"]
      policy: one_factor
session:
  secret: "<secret: auth.session_secret>"
  name: artisanhub_session
  expiration: 12h
  inactivity: 2h
  remember_me: 30d
  cookies:
    - domain: "hub.example.org"
      authelia_url: "https://hub.example.org/authelia"
      default_redirection_url: "https://hub.example.org/"
  redis:
    host: "authelia-sessions"
    port: 6379
    password: "<secret: auth.sessions_password>"
regulation:
  max_retries: 5
  find_time: 2m
  ban_time: 10m
storage:
  encryption_key: "<secret: auth.storage_key>"
  postgres:
    address: "tcp://postgres:5432"
    database: "authelia"
    username: "authelia"
    password: "<secret: auth.db_password>"
notifier:
  filesystem:
    filename: /config/notifications.txt
identity_providers:
  oidc:
    hmac_secret: "<secret: auth.hmac_secret>"
    jwks:
      - key_id: artisanhub
        algorithm: RS256
        use: sig
        key: |
          <secret: auth.jwks_key>
    claims_policies:
      hub:
        id_token: [email, email_verified, name, preferred_username, groups]
    clients:
      - client_id: "artisanhub"
        client_name: OpenPrintHQ
        client_secret: "$pbkdf2-sha512$310000$qrHGT3mqZGDZgRK5og33HQ$sNA4QYLyCcEog.COr5lKo3CySU.VOGs2brwHyQFhW0WyLuZy8GV8qN/HjlsGSxT/Vs7WAEyuD77qcShSLI7sEQ"
        public: false
        authorization_policy: one_factor
        consent_mode: implicit
        claims_policy: hub
        require_pkce: true
        pkce_challenge_method: S256
        redirect_uris: ["https://hub.example.org/auth/callback"]
        scopes: [openid, email, profile, groups, offline_access]
        grant_types: [authorization_code, refresh_token]
        response_types: [code]
        token_endpoint_auth_method: client_secret_basic
      - client_id: "artisanhub-models"
        client_name: OpenPrintHQ Models
        client_secret: "$pbkdf2-sha512$310000$9EHV2I.h.3n9ReAKMpxvKA$EyJCfeJC9Owaldc3ID3DcbDLZxM4u6H62Akkgewbrx0bppf/4qkjc1/xQDYnRTtPoAAl/v8hVPy3tQ.afBlmgA"
        public: false
        authorization_policy: one_factor
        consent_mode: implicit
        claims_policy: hub
        redirect_uris: ["https://hub.example.org/apps/models/api/auth/oidc/callback"]
        scopes: [openid, email, profile, groups]
        grant_types: [authorization_code]
        response_types: [code]
        token_endpoint_auth_method: client_secret_basic
```

Beside it, `assets/locales/en/install.json` gives the sign-in page the installation's name:

```json
{"name": "My workshop"}
```

## Caddy's configuration

Put this in Caddy's config volume as `Caddyfile`, with `lan.crt` (the hub's certificate followed by your authority's) and `lan.key` beside it for a hub used at home. The `handle_errors` block shows a page of your own when the hub does not answer: put it beside the Caddyfile as `error.html`, or leave the block out.

```
# Caddy for example, written by the OpenPrintHQ installer. Changes here are replaced.

{
	admin off
	auto_https disable_certs
}

https://hub.example.org {
	tls /etc/caddy/lan.crt /etc/caddy/lan.key
	request_header -Remote-User
	request_header -Remote-Groups
	request_header -Remote-Email
	request_header -Remote-Name
	request_header -Remote-Session-*
	request_header -X-Authentik-*
	request_header -X-Ophq-*
	request_header -X-Ahi-Manage
	@authelia path /authelia /authelia/*
	handle @authelia {
		reverse_proxy authelia:9091 {
			header_down X-Frame-Options SAMEORIGIN
			header_down Content-Security-Policy "frame-ancestors 'none'" "frame-ancestors 'self'"
			flush_interval -1
		}
	}
	@apps_farm path /apps/farm /apps/farm/*
	handle @apps_farm {
		reverse_proxy openprinthq-router:80 {
			flush_interval -1
		}
	}
	@apps_models path /apps/models /apps/models/*
	handle @apps_models {
		forward_auth authelia:9091 {
			uri /authelia/api/authz/forward-auth
			copy_headers Remote-User Remote-Groups Remote-Email Remote-Name
			@denied status 403
			handle_response @denied {
				redir * /authelia/denied?app=the%20model%20library 302
			}
		}
		reverse_proxy models:3000 {
			flush_interval -1
		}
	}
	@link path /link /link/*
	handle @link {
		reverse_proxy link-server:8080 {
			flush_interval -1
		}
	}
	@manage path /manage /manage/*
	handle @manage {
		forward_auth authelia:9091 {
			uri /authelia/api/authz/forward-auth
			copy_headers Remote-User Remote-Groups Remote-Email Remote-Name
			@denied status 403
			handle_response @denied {
				redir * /authelia/denied?app=the%20installer 302
			}
		}
		reverse_proxy ahi-manager:18367 {
			header_up X-Ahi-Manage {env.AHI_MANAGE_SECRET}
			flush_interval -1
		}
	}
	handle {
		reverse_proxy hub:8080 {
			flush_interval -1
		}
	}
	handle_errors 502 503 504 {
		root * /etc/caddy
		header Cache-Control "no-store"
		@starting file /starting.html
		handle @starting {
			rewrite * /starting.html
			file_server {
				status 503
			}
		}
		handle {
			vars ahi_installer "http://{http.request.host}:18367/"
			rewrite * /error.html
			templates
			file_server {
				status {err.status_code}
			}
		}
	}
}
```

## Checks

These are the checks the installer runs, with what each needs. Do the same by hand.

### Sign in to the hub

Step ID: `auth.signin`

Open the hub and sign in with your login, the username and password you chose before the install. The first person in the hub-admins group to sign in becomes the hub's owner.

**How it is checked:** Asks the hub whether its workspace has an owner who signed in.

This is checked once the hub is running.

You can leave this step for later; the installation finishes with it listed as pending.

### Choose where backups go

Step ID: `backup.setup`

Every night the installer backs up everything the hub needs to be rebuilt: its databases, the logins, the pictures and timelapses, and your model files, keeping the last 7 days and 4 weeks. The model files (STL, 3MF, G-code) are copied whole the first time and after that only what changed. Choose where they go: a folder on this machine, ideally on another disk or a network share mounted here, an S3-compatible bucket, or an SFTP server; and a passphrase. Backups are encrypted with the passphrase, and nobody can restore one without it, including us: keep it somewhere safe.

**You will need:**

- Where backups go (text, required). A folder on this machine, such as /srv/artisanhub-backups (made if it does not exist); an S3-compatible bucket, such as s3://my-bucket/openprinthq, adding ?endpoint=https://...&region=... for a provider other than Amazon; or an SFTP server, such as sftp://user@backup.example.com:22/openprinthq.
- S3 access key (secret, kept encrypted, optional). Only for a bucket: a key that may read, write and delete in it.
- S3 secret key (secret, kept encrypted, optional). Only for a bucket.
- SFTP password (secret, kept encrypted, optional). Only for an SFTP server.
- Backup passphrase (secret, kept encrypted, required). At least 12 characters. It cannot be recovered if lost.
- Backup passphrase again (secret, kept encrypted, required).

**How it is checked:** Writes a test file to the folder from a short-lived container and removes it, then keeps a key made from the passphrase so nightly backups can run. The passphrase itself is not kept.

You can leave this step for later; the installation finishes with it listed as pending.

### Set up the hub's database on your PostgreSQL

Step ID: `database.adopt`

The installer creates a database and a user for the hub on the PostgreSQL server you already run. It needs an administrator login for that, once. The administrator password is used for this step only: it is not saved, not written into the plan and not included in backups. The hub gets its own user with a new password that only it knows.

**Where:** [PostgreSQL documentation on roles](https://www.postgresql.org/docs/16/sql-createrole.html)

**You will need:**

- Server address (text, required). The host name or IP address of the PostgreSQL server.
- Port (text, optional).
- Administrator user (text, required). A user allowed to create databases and roles, often postgres.
- Administrator password (secret, kept encrypted, required).
- Database name for the hub (text, optional).
- User name for the hub (text, optional).

**How it is checked:** Signs in as the administrator, creates the hub's user and database if they do not exist, then signs in as the hub's user and writes and reads a table. The administrator password is then discarded.

This step must pass before the installation can finish.

### Create the hub's database by hand

Step ID: `database.manual`

If you would rather not give the installer an administrator login, create the database and user yourself, signed in to your PostgreSQL server as an administrator (for example with psql):

CREATE ROLE artisanhub WITH LOGIN PASSWORD 'choose-a-long-password';
CREATE DATABASE artisanhub OWNER artisanhub;

Use your own password. Then give the installer the details below.

**Where:** [PostgreSQL documentation on roles](https://www.postgresql.org/docs/16/sql-createrole.html)

**You will need:**

- Server address (text, required).
- Port (text, optional).
- Database name (text, optional).
- User name (text, optional).
- Password (secret, kept encrypted, required).

**How it is checked:** Signs in as that user and writes and reads a table.

This step must pass before the installation can finish.

### Point your reverse proxy at the hub

Step ID: `proxy.adopt`

You chose to keep the reverse proxy you already run. Add the hub to it with the configuration below for your proxy, or follow the steps for Nginx Proxy Manager or NPMplus, then check it here. The hub is listening on this machine's port shown in the configuration.

**Where:** [Reverse proxy basics](https://caddyserver.com/docs/quick-starts/reverse-proxy)

**Download:** Caddyfile for Caddy (`proxy-config/caddy` in the install API)

**Download:** Server blocks for nginx (`proxy-config/nginx` in the install API)

**Download:** Dynamic configuration for Traefik (`proxy-config/traefik` in the install API)

**Download:** Steps for Nginx Proxy Manager or NPMplus (`proxy-config/npm` in the install API)

**How it is checked:** Asks the hub for a one-time token, requests it at the hub's public address through your proxy, and checks that this hub received it and that it came through a proxy.

This is checked once the hub is running.

You can leave this step for later; the installation finishes with it listed as pending.

### Check the hub from outside your network

Step ID: `reach.outside`

The hub is meant to be used away from home, so check that it can be reached from the internet. From a device that is not on your network (a phone with Wi-Fi off works), run the command shown, or open its address in a browser, then check here. The command carries a one-time code that expires after 30 minutes.

**How it is checked:** Asks the hub whether the one-time code arrived. Until it has, checking again shows the command.

This is checked once the hub is running.

You can leave this step for later; the installation finishes with it listed as pending.

### Check the store from outside your network

Step ID: `reach.store`

Customers reach the store from the internet, so check that they can. From a device that is not on your network (a phone with Wi-Fi off works), open the address shown, or run the command, then check here. The address carries a one-time code that expires after 30 minutes.

**How it is checked:** Asks the store whether the one-time code arrived. Until it has, checking again shows the address.

This is checked once the hub is running.

You can leave this step for later; the installation finishes with it listed as pending.

### Connect your Spoolman

Step ID: `spoolman.connect`

The hub keeps its filament inventory in Spoolman. Give the address you open Spoolman at. The hub must be able to reach it too, so use an address that works from this machine, not localhost.

**Where:** [Spoolman installation guide](https://github.com/Donkie/Spoolman/wiki/Installation)

**You will need:**

- Spoolman address (web address, required). Include http:// and the port, for example http://192.0.2.10:7912.

**How it is checked:** Asks Spoolman's API for its version at the address followed by /api/v1/info.

This step must pass before the installation can finish.
