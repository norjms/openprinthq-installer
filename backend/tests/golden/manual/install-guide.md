# Installing ArtisanHub by hand

Generated from the ArtisanHub installer's own definitions: the same components, settings, order and checks it uses. Follow it to install the open hub without the installer. The example uses `hub.example.org` for the hub, with Authentik at `hub.example.org/apps/auth`, a hub used at home, and every component run alongside the hub; leave out any component you already run.

## What you are building

| Container | Alias on the network | Image | Volumes | Published ports |
|---|---|---|---|---|
| `artisanhub-database-postgres` | `postgres` | `postgres:16.15-alpine@sha256:aa6cb33cf4c19c765cefcf48d96176258800870a9a1e930ad126200f9d825139` | `artisanhub-database-data` at `/var/lib/postgresql/data` | none |
| `artisanhub-spoolman-spoolman` | `spoolman` | `ghcr.io/donkie/spoolman:0.27.1@sha256:1ebb4f6a62c2e72a07f18b07ebfdbd96322f5bc2eb72570af3088f68d7c393b1` | `artisanhub-spoolman-data` at `/home/app/.local/share/spoolman` | none |
| `artisanhub-auth-authentik-db` | `authentik-db` | `postgres:16.15-alpine@sha256:aa6cb33cf4c19c765cefcf48d96176258800870a9a1e930ad126200f9d825139` | `artisanhub-auth-db` at `/var/lib/postgresql/data` | none |
| `artisanhub-auth-authentik-server` | `authentik-server` | `ghcr.io/goauthentik/server:2026.8.5@sha256:602227a86455d6772e3d16b7d852713c4f864f40df5df894abd1285bb53979a5` | `artisanhub-auth-data` at `/data` | none |
| `artisanhub-auth-authentik-worker` | `authentik-worker` | `ghcr.io/goauthentik/server:2026.8.5@sha256:602227a86455d6772e3d16b7d852713c4f864f40df5df894abd1285bb53979a5` | `artisanhub-auth-data` at `/data` | none |
| `artisanhub-openprinthq-openprinthq-db` | `openprinthq-db` | `postgres:16.15-alpine@sha256:aa6cb33cf4c19c765cefcf48d96176258800870a9a1e930ad126200f9d825139` | `artisanhub-openprinthq-db` at `/var/lib/postgresql/data`, `artisanhub-openprinthq-db-init` at `/docker-entrypoint-initdb.d` | none |
| `artisanhub-openprinthq-openprinthq-slicer` | `openprinthq-slicer` | `ghcr.io/maziggy/orca-slicer-api:latest@sha256:cbe114741495e873d3723888edc48df6e3961e766ccd38986c4384cdd8423990` | `artisanhub-openprinthq-slicer` at `/app/data` | none |
| `artisanhub-openprinthq-openprinthq-engine` | `openprinthq-engine` | `ghcr.io/norjms/openprinthq-engine:sha-73c3b8d@sha256:1570f3019ad683c3d73ea433f5209aa0728d7a013dede03d332eba003ca53610` | `artisanhub-openprinthq-engine-data` at `/app/data`, `artisanhub-openprinthq-engine-logs` at `/app/logs` | none |
| `artisanhub-openprinthq-openprinthq-go2rtc` | `openprinthq-go2rtc` | `alexxit/go2rtc:1.9.15@sha256:e098de5c2f8040dc3d4784ed2d5cfdac3b0979f9349afe587ef6a670a14b9f4d` | `artisanhub-openprinthq-go2rtc` at `/config` | none |
| `artisanhub-openprinthq-openprinthq-control-plane` | `openprinthq-control-plane` | `ghcr.io/norjms/artisan-hub-farm-control-plane:sha-662890c@sha256:bd17d0e4a1578bbd35860bf4d606d878a878720740d706bd146f2a6dc4f58dde` | none | none |
| `artisanhub-openprinthq-openprinthq-web` | `openprinthq-web` | `ghcr.io/norjms/artisan-hub-farm-web:sha-662890c@sha256:b0e2f25b41a0ae7789e4fbf17add22c86035a9e10a0ff509f822f158f5bd0c85` | none | none |
| `artisanhub-openprinthq-openprinthq-router` | `openprinthq-router` | `ghcr.io/norjms/artisan-hub-farm-router:sha-662890c@sha256:ace9242649a5537fecc72d96622a13566db546d5c743eab00b76562affe38f31` | `artisanhub-openprinthq-router` at `/etc/nginx/templates` | none |
| `artisanhub-hub-hub` | `hub` | `ghcr.io/norjms/artisan-hub:7006c0b@sha256:e70aa73ae715e8c0ce5bc1e507fbee30104d6c490e72363627ba3c5ecfe68a6d` | `artisanhub-hub-data` at `/data`, `artisanhub-hub-library` at `/srv/library` | none |
| `artisanhub-hub-hub-worker` | `hub-worker` | `ghcr.io/norjms/artisan-hub:7006c0b@sha256:e70aa73ae715e8c0ce5bc1e507fbee30104d6c490e72363627ba3c5ecfe68a6d` | `artisanhub-hub-data` at `/data`, `artisanhub-hub-library` at `/srv/library` | none |
| `artisanhub-proxy-npmplus` | `npmplus` | `zoeyvid/npmplus:2026-10-22-r1@sha256:244fbf14f0c8bfb969434bfacba14ba71f8eee9911a2466035e640d64e594178` | `artisanhub-proxy-data` at `/data` | 80, 443 |

## In this order

1. **Generate passwords and keys.** Generate a long random value for every setting below shown as a secret, for example with `openssl rand -base64 36`, and keep them somewhere safe. For a hub used only at home, also make a certificate authority limited to your own domain and a certificate for the hub's and Authentik's names from it, for the last step.
2. **Download the components.** Pull each image by the exact digest in the table, so you run what the installer was tested with.
3. **Create the private network.** Create one private bridge network for the stack, for example `docker network create artisanhub`. Every container joins it under the alias in the table; nothing but the proxy publishes a port.
4. **Start the database.** Start PostgreSQL with its volume and wait until it accepts connections. If you bring your own PostgreSQL instead, create a role and database for the hub owned by that role.
5. **Start Spoolman.** Start Spoolman with its volume and wait until /api/v1/info answers.
6. **Start Authentik.** Start Authentik's database, then its server and worker, with the settings below. Never give the worker the Docker socket. The first start runs Authentik's migrations and takes a few minutes.
7. **Set up sign-in for the hub in Authentik.** Authentik's first start gives akadmin the API token you generated and no password, and with a bootstrap token it keeps its initial setup page closed. To choose that password, run `docker exec artisanhub-auth-authentik-server ak create_recovery_key 30 akadmin`. Within 30 minutes, open the path it prints on Authentik's address, such as `https://hub.example.org/apps/auth/recovery/use-token/...`, and set the password under Directory, Users. Then create the groups hub-admins and hub-users, an OAuth2/OpenID provider for the hub (confidential, client ID `artisanhub`, the client secret you generated, redirect URI `https://hub.example.org/auth/callback`, the default implicit-consent authorization flow) and an application using it. Put akadmin in hub-admins: the first person in that group to sign in becomes the hub's owner. The blueprint the installer offers for an existing Authentik does the same.
8. **Start ArtisanHub Farm and set up its owner.** Only when OpenPrintHQ is the farm and you want it installed too, as ArtisanHub Farm at `https://hub.example.org/apps/farm`. In Authentik, create the groups openprinthq-owners and openprinthq-users and put akadmin in openprinthq-owners, then a proxy provider in forward-auth (single application) mode for `https://hub.example.org`, an application using it with the launch URL `https://hub.example.org/apps/farm/`, and add that provider to the embedded outpost, whose Authentik address is `https://hub.example.org/apps/auth/`. Put the router configuration below in the router's template volume and the engine's database script in the database's init volume, then start the farm's containers. Make its owner by sending `POST /api/instance/claim` to the control-plane on the stack network with the headers `X-ophq-gateway` (the gateway secret) and `X-authentik-email` (akadmin's address), and an API key for the hub with `POST /api/api-keys` and the scope control.
9. **Start the hub and wait for it to be ready.** Start the hub and its worker with the settings below and wait until /healthz reports ready.
10. **Set up the hub: workspace, print farm and installer key.** Open the hub. With no one set up yet it asks for the setup token you generated, the print farm (Legacy farm or OpenPrintHQ, fixed from then on) and the workspace name. The hub's setup API, POST /api/setup/v1/initialize, does the same.
11. **Connect the hub to the other components.** In the hub's settings, connect Spoolman at its address on the stack network and test it. With ArtisanHub Farm installed, connect it too as OpenPrintHQ: address `http://openprinthq-router:80/apps/farm`, public address `https://hub.example.org/apps/farm`, use as farm on, and the API key; then test it.
12. **Create the DNS records at Cloudflare.** For names reached from the internet, add an A record for each pointing at your home's public address: the hub's not proxied by Cloudflare, since uploads never go through it, and a store's proxied. With Cloudflare, an API token that may edit DNS lets the proxy prove each name by a DNS record instead of on port 80.
13. **Start the reverse proxy.** Start the reverse proxy, publishing ports 80 and 443 only.
14. **Route the hub's address through the proxy, with its certificate.** Route the hub's name to the hub on port 8080, with its certificate: from Let's Encrypt for a hub used away from home, or from your own authority for one used at home. Send the path /apps/auth of that name to Authentik on port 9000, and with ArtisanHub Farm the path /apps/farm to the farm's router on port 80, each whole. Allow uploads of any size.
15. **Set up the store and connect it to the hub.** For a store of your own: run MariaDB and WordPress on the same network, route the store's own name to WordPress on port 80 with its certificate, then with WP-CLI install WordPress at that name, install WooCommerce 11.2.2, set the store's country, currency, units and taxes, turn on pretty permalinks, and put the hub's connector in wp-content/mu-plugins. In WooCommerce make a Read/Write REST key and order.created and order.updated webhooks to the hub's /hooks/woo with a secret, then give the hub the store's address, the key, the secret and the webhook secret in its settings. For a store you already run, do only the last two.
16. **Connect the store through Cloudflare Tunnel.** For a store behind a router that cannot forward ports: make a Cloudflare Tunnel, give it a public hostname for the store's name with the service http://store-wordpress:80, and run cloudflared with the tunnel's token on the same network.

## Settings for each container

### `artisanhub-database-postgres`

| Setting | Value |
|---|---|
| `POSTGRES_DB` | `hub` |
| `POSTGRES_USER` | `hub` |
| `POSTGRES_PASSWORD` | <secret: database.password> |

### `artisanhub-spoolman-spoolman`

No settings.

### `artisanhub-auth-authentik-db`

| Setting | Value |
|---|---|
| `POSTGRES_DB` | `authentik` |
| `POSTGRES_USER` | `authentik` |
| `POSTGRES_PASSWORD` | <secret: auth.db_password> |

### `artisanhub-auth-authentik-server`

Command: `server`

| Setting | Value |
|---|---|
| `AUTHENTIK_BOOTSTRAP_EMAIL` | `admin@hub.example.org` |
| `AUTHENTIK_POSTGRESQL__HOST` | `authentik-db` |
| `AUTHENTIK_POSTGRESQL__NAME` | `authentik` |
| `AUTHENTIK_POSTGRESQL__USER` | `authentik` |
| `AUTHENTIK_WEB__PATH` | `/apps/auth/` |
| `AUTHENTIK_BOOTSTRAP_TOKEN` | <secret: auth.bootstrap_token> |
| `AUTHENTIK_POSTGRESQL__PASSWORD` | <secret: auth.db_password> |
| `AUTHENTIK_SECRET_KEY` | <secret: auth.secret_key> |

### `artisanhub-auth-authentik-worker`

Command: `worker`

| Setting | Value |
|---|---|
| `AUTHENTIK_BOOTSTRAP_EMAIL` | `admin@hub.example.org` |
| `AUTHENTIK_POSTGRESQL__HOST` | `authentik-db` |
| `AUTHENTIK_POSTGRESQL__NAME` | `authentik` |
| `AUTHENTIK_POSTGRESQL__USER` | `authentik` |
| `AUTHENTIK_WEB__PATH` | `/apps/auth/` |
| `AUTHENTIK_BOOTSTRAP_TOKEN` | <secret: auth.bootstrap_token> |
| `AUTHENTIK_POSTGRESQL__PASSWORD` | <secret: auth.db_password> |
| `AUTHENTIK_SECRET_KEY` | <secret: auth.secret_key> |

### `artisanhub-openprinthq-openprinthq-db`

| Setting | Value |
|---|---|
| `POSTGRES_DB` | `ophq_control` |
| `POSTGRES_USER` | `ophq` |
| `POSTGRES_PASSWORD` | <secret: openprinthq.db_password> |

### `artisanhub-openprinthq-openprinthq-slicer`

| Setting | Value |
|---|---|
| `PORT` | `3000` |

### `artisanhub-openprinthq-openprinthq-engine`

| Setting | Value |
|---|---|
| `PORT` | `8000` |
| `SLICER_API_URL` | `http://openprinthq-slicer:3000` |
| `TZ` | `Etc/UTC` |
| `DATABASE_URL` | postgresql+asyncpg://ophq:<secret: openprinthq.db_password>@openprinthq-db:5432/ophq_engine |

### `artisanhub-openprinthq-openprinthq-go2rtc`

No settings.

### `artisanhub-openprinthq-openprinthq-control-plane`

| Setting | Value |
|---|---|
| `OPHQ_ENGINE_URL` | `http://openprinthq-engine:8000` |
| `OPHQ_GO2RTC_URL` | `http://openprinthq-go2rtc:1984` |
| `OPHQ_OWNER_GROUP` | `openprinthq-owners` |
| `OPHQ_PUBLIC_URL` | `https://hub.example.org/apps/farm` |
| `OPHQ_SLICER_URL` | `http://openprinthq-slicer:3000` |
| `OPHQ_SPOOLMAN_URL` | `http://spoolman:8000` |
| `OPHQ_TZ` | `Etc/UTC` |
| `OPHQ_USER_GROUP` | `openprinthq-users` |
| `PORT` | `8080` |
| `DATABASE_URL` | postgresql://ophq:<secret: openprinthq.db_password>@openprinthq-db:5432/ophq_control |
| `OPHQ_GATEWAY_SECRET` | <secret: openprinthq.gateway_secret> |
| `SESSION_SECRET` | <secret: openprinthq.session_secret> |

### `artisanhub-openprinthq-openprinthq-web`

| Setting | Value |
|---|---|
| `NODE_ENV` | `production` |

### `artisanhub-openprinthq-openprinthq-router`

| Setting | Value |
|---|---|
| `OPHQ_ROUTER_CONF` | `8d4b7cdd877ea0a5` |
| `OPHQ_GATEWAY_SECRET` | <secret: openprinthq.gateway_secret> |

### `artisanhub-hub-hub`

| Setting | Value |
|---|---|
| `HUB_ADMIN_GROUP` | `hub-admins` |
| `HUB_OIDC_CLIENT_ID` | `artisanhub` |
| `HUB_OIDC_ISSUER` | `https://hub.example.org/apps/auth/application/o/artisanhub/` |
| `HUB_PUBLIC_URL` | `https://hub.example.org` |
| `HUB_USER_GROUPS` | `hub-users` |
| `HUB_DATABASE_URL` | postgresql://hub:<secret: database.password>@postgres:5432/hub |
| `HUB_OIDC_CA_PEM` | <your certificate authority's certificate, in PEM> |
| `HUB_OIDC_CLIENT_SECRET` | <secret: auth.client_secret> |
| `HUB_SESSION_SECRET` | <secret: hub.session_secret> |
| `HUB_SETUP_TOKEN` | <secret: hub.setup_token> |

### `artisanhub-hub-hub-worker`

Command: `python -m app.worker`

| Setting | Value |
|---|---|
| `HUB_ADMIN_GROUP` | `hub-admins` |
| `HUB_OIDC_CLIENT_ID` | `artisanhub` |
| `HUB_OIDC_ISSUER` | `https://hub.example.org/apps/auth/application/o/artisanhub/` |
| `HUB_PUBLIC_URL` | `https://hub.example.org` |
| `HUB_USER_GROUPS` | `hub-users` |
| `HUB_DATABASE_URL` | postgresql://hub:<secret: database.password>@postgres:5432/hub |
| `HUB_OIDC_CA_PEM` | <your certificate authority's certificate, in PEM> |
| `HUB_OIDC_CLIENT_SECRET` | <secret: auth.client_secret> |
| `HUB_SESSION_SECRET` | <secret: hub.session_secret> |
| `HUB_SETUP_TOKEN` | <secret: hub.setup_token> |

### `artisanhub-proxy-npmplus`

| Setting | Value |
|---|---|
| `ACME_SERVER` | `https://acme.invalid/directory` |
| `INITIAL_ADMIN_EMAIL` | `admin@hub.example.org` |
| `INITIAL_DEFAULT_PAGE` | `444` |
| `TZ` | `Etc/UTC` |
| `INITIAL_ADMIN_PASSWORD` | <secret: proxy.admin_password> |

## ArtisanHub Farm's router configuration

Put this in the router's template volume as `default.conf.template`. nginx fills in the gateway secret from the router's settings when it starts. It sends everyone through Authentik's forward-auth, except requests that carry an OpenPrintHQ API key and print-host uploads, which OpenPrintHQ checks itself.

```nginx
# ArtisanHub Farm at https://hub.example.org/apps/farm, generated by the ArtisanHub installer for example.
# People sign in through Authentik's forward-auth here; the proxy in front only forwards.

map $http_upgrade $connection_upgrade {
    default upgrade;
    "" "";
}

# A request carrying an OpenPrintHQ API key is judged by the key alone.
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

server {
    listen 80;
    server_name _;
    # Model and plate uploads reach the farm whole.
    client_max_body_size 0;
    # TLS ends at the proxy in front, so a redirect stays relative rather than naming http://.
    absolute_redirect off;
    resolver 127.0.0.11 valid=10s ipv6=off;

    location /outpost.goauthentik.io {
        internal;
        set $authentik http://authentik-server:9000;
        proxy_pass $authentik;
        proxy_set_header Host $host;
        proxy_set_header X-Original-URL https://$host$request_uri;
        add_header Set-Cookie $auth_cookie;
        auth_request_set $auth_cookie $upstream_http_set_cookie;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
    }

    location @signin {
        internal;
        add_header Set-Cookie $auth_cookie;
        return 302 /outpost.goauthentik.io/start?rd=https://$host$request_uri;
    }

    # For the installer's check: through here to the outpost, which answers without a sign-in.
    location = /apps/farm/__outpost_ping {
        set $authentik_ping http://authentik-server:9000;
        rewrite ^ /outpost.goauthentik.io/ping break;
        proxy_pass $authentik_ping;
        proxy_set_header Host $host;
    }

    # Only ever called between the farm's own containers.
    location /apps/farm/api/internal/ {
        return 404;
    }

    location /apps/farm/api/ {
        if ($ophq_key) {
            rewrite ^/apps/farm(/.*)$ /__ophq_key$1 last;
        }
        auth_request /outpost.goauthentik.io/auth/nginx;
        error_page 401 = @signin;
        auth_request_set $auth_cookie $upstream_http_set_cookie;
        add_header Set-Cookie $auth_cookie;
        auth_request_set $ak_email $upstream_http_x_authentik_email;
        auth_request_set $ak_name $upstream_http_x_authentik_name;
        auth_request_set $ak_username $upstream_http_x_authentik_username;
        auth_request_set $ak_groups $upstream_http_x_authentik_groups;
        proxy_set_header X-authentik-email $ak_email;
        proxy_set_header X-authentik-name $ak_name;
        proxy_set_header X-authentik-username $ak_username;
        proxy_set_header X-authentik-groups $ak_groups;
        proxy_set_header X-ophq-gateway ${OPHQ_GATEWAY_SECRET};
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
    }

    # Print-host uploads carry their own token, which the farm checks.
    location /apps/farm/printhost/ {
        proxy_set_header X-authentik-email "";
        proxy_set_header X-authentik-name "";
        proxy_set_header X-authentik-username "";
        proxy_set_header X-authentik-groups "";
        proxy_set_header X-ophq-gateway "";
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
        auth_request /outpost.goauthentik.io/auth/nginx;
        error_page 401 = @signin;
        auth_request_set $auth_cookie $upstream_http_set_cookie;
        add_header Set-Cookie $auth_cookie;
        auth_request_set $ak_email $upstream_http_x_authentik_email;
        auth_request_set $ak_name $upstream_http_x_authentik_name;
        auth_request_set $ak_username $upstream_http_x_authentik_username;
        auth_request_set $ak_groups $upstream_http_x_authentik_groups;
        proxy_set_header X-authentik-email $ak_email;
        proxy_set_header X-authentik-name $ak_name;
        proxy_set_header X-authentik-username $ak_username;
        proxy_set_header X-authentik-groups $ak_groups;
        proxy_set_header X-ophq-gateway ${OPHQ_GATEWAY_SECRET};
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

And this in the database's init volume as `10-openprinthq-engine.sql`:

```sql
CREATE DATABASE ophq_engine OWNER ophq;
```

## Checks

These are the checks the installer runs, with what each needs. Do the same by hand.

### Set up sign-in in Authentik with a blueprint

Step ID: `auth.blueprint`

If you would rather not give the installer a token, download the blueprint below and import it in Authentik's admin interface: Customization, Blueprints, Import. It makes the hub's provider, application and groups. It holds the hub's client secret, so keep the file private. Then give the address of your Authentik.

**Where:** [Authentik blueprints](https://docs.goauthentik.io/docs/customize/blueprints/)

**Download:** [Blueprint for Authentik](auth-blueprint)

**You will need:**

- Authentik address (web address, required). For example https://auth.example.org

**How it is checked:** Fetches the hub's issuer discovery document from Authentik.

This step must pass before the installation can finish.

### Connect your Authentik

Step ID: `auth.connect`

The hub signs people in through Authentik. Give the address of yours and an API token, and the installer sets up the hub's sign-in there: an OAuth2 provider, an application, and the groups hub-admins and hub-users. Create the token in Authentik's admin interface under Directory, Tokens and App passwords, for a user allowed to manage providers, applications and groups. The token is used for this step only and not kept. People in hub-admins can manage the hub; the first of them to sign in becomes its owner.

**Where:** [Authentik API tokens](https://docs.goauthentik.io/docs/developer-docs/api/)

**You will need:**

- Authentik address (web address, required). For example https://auth.example.org
- API token (secret, kept encrypted, required).

**How it is checked:** Creates or updates the provider, application and groups, changing nothing that is already right, then fetches the hub's issuer discovery document from Authentik.

This step must pass before the installation can finish.

### Sign in to the hub

Step ID: `auth.signin`

Open the hub and sign in with an Authentik account in the hub-admins group. The first such person to sign in becomes the hub's owner.

**How it is checked:** Asks the hub whether its workspace has an owner who signed in through Authentik.

This is checked once the hub is running.

You can leave this step for later; the installation finishes with it listed as pending.

### Choose where backups go

Step ID: `backup.setup`

Every night the installer backs up the hub's database, Spoolman, Authentik and the hub's files to a folder on this machine, keeping the last 7 days and 4 weeks. Choose the folder, ideally on another disk or a network share mounted here, and a passphrase. Backups are encrypted with the passphrase, and nobody can restore one without it, including us: keep it somewhere safe.

**You will need:**

- Backup folder on this machine (text, required). A full path such as /srv/artisanhub-backups. It is created if it does not exist.
- Backup passphrase (secret, kept encrypted, required). At least 12 characters. It cannot be recovered if lost.
- Backup passphrase again (secret, kept encrypted, required).

**How it is checked:** Writes a test file to the folder from a short-lived container and removes it, then keeps a key made from the passphrase so nightly backups can run. The passphrase itself is not kept.

This is checked once the hub is running.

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

### Connect your Spoolman

Step ID: `spoolman.connect`

The hub keeps its filament inventory in Spoolman. Give the address you open Spoolman at. The hub must be able to reach it too, so use an address that works from this machine, not localhost.

**Where:** [Spoolman installation guide](https://github.com/Donkie/Spoolman/wiki/Installation)

**You will need:**

- Spoolman address (web address, required). Include http:// and the port, for example http://192.0.2.10:7912.

**How it is checked:** Asks Spoolman's API for its version at the address followed by /api/v1/info.

This step must pass before the installation can finish.
