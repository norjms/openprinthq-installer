# Manual setup guide

Generated from the ArtisanHub installer's step definitions. Each section is one step the installer performs or checks for you; this guide is how to do the same by hand.

## Set up sign-in in Authentik with a blueprint

Step ID: `auth.blueprint`

If you would rather not give the installer a token, download the blueprint below and import it in Authentik's admin interface: Customization, Blueprints, Import. It makes the hub's provider, application and groups. It holds the hub's client secret, so keep the file private. Then give the address of your Authentik.

**Where:** [Authentik blueprints](https://docs.goauthentik.io/docs/customize/blueprints/)

**Download:** [Blueprint for Authentik](auth-blueprint)

**You will need:**

- Authentik address (web address, required). For example https://auth.example.org

**How it is checked:** Fetches the hub's issuer discovery document from Authentik.

This step must pass before the installation can finish.

## Connect your Authentik

Step ID: `auth.connect`

The hub signs people in through Authentik. Give the address of yours and an API token, and the installer sets up the hub's sign-in there: an OAuth2 provider, an application, and the groups hub-admins and hub-users. Create the token in Authentik's admin interface under Directory, Tokens and App passwords, for a user allowed to manage providers, applications and groups. The token is used for this step only and not kept. People in hub-admins can manage the hub; the first of them to sign in becomes its owner.

**Where:** [Authentik API tokens](https://docs.goauthentik.io/docs/developer-docs/api/)

**You will need:**

- Authentik address (web address, required). For example https://auth.example.org
- API token (secret, kept encrypted, required).

**How it is checked:** Creates or updates the provider, application and groups, changing nothing that is already right, then fetches the hub's issuer discovery document from Authentik.

This step must pass before the installation can finish.

## Sign in to the hub

Step ID: `auth.signin`

Open the hub and sign in with an Authentik account in the hub-admins group. The first such person to sign in becomes the hub's owner.

**How it is checked:** Asks the hub whether its workspace has an owner who signed in through Authentik.

This is checked once the hub is running.

You can leave this step for later; the installation finishes with it listed as pending.

## Choose where backups go

Step ID: `backup.setup`

Every night the installer backs up the hub's database, Spoolman, Authentik and the hub's files to a folder on this machine, keeping the last 7 days and 4 weeks. Choose the folder, ideally on another disk or a network share mounted here, and a passphrase. Backups are encrypted with the passphrase, and nobody can restore one without it, including us: keep it somewhere safe.

**You will need:**

- Backup folder on this machine (text, required). A full path such as /srv/artisanhub-backups. It is created if it does not exist.
- Backup passphrase (secret, kept encrypted, required). At least 12 characters. It cannot be recovered if lost.
- Backup passphrase again (secret, kept encrypted, required).

**How it is checked:** Writes a test file to the folder from a short-lived container and removes it, then keeps a key made from the passphrase so nightly backups can run. The passphrase itself is not kept.

This is checked once the hub is running.

You can leave this step for later; the installation finishes with it listed as pending.

## Set up the hub's database on your PostgreSQL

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

## Create the hub's database by hand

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

## Service API token

Step ID: `example.api_token`

The installer needs a token to talk to the service. Create one in the service's admin page and paste it here. It is stored encrypted and never written into the plan.

**Where:** [Open the token page](https://example.com/admin/tokens)

**You will need:**

- API token (secret, kept encrypted, required).

**How it is checked:** Checks the token has the expected length and characters.

You can leave this step for later; the installation finishes with it listed as pending.

## Existing service answers

Step ID: `example.service_health`

If you already run this service, the installer connects to it instead of installing another copy. Give the address you use to open it.

**Where:** [Open the service's status page](https://example.com/admin/status)

**You will need:**

- Service address (web address, required). Include http:// or https:// and the port if it is not the default.

**How it is checked:** Requests the address followed by /health and expects a 200 answer with status ok.

You can leave this step for later; the installation finishes with it listed as pending.

## Data folder is writable

Step ID: `local.data_dir_writable`

The installer keeps its plan, backups and logs in its data folder. This checks that it can write there before anything else happens.

**How it is checked:** Writes a small test file in the data folder and deletes it again.

This step must pass before the installation can finish.

## Add your printers to ArtisanHub Farm

Step ID: `openprinthq.printers`

ArtisanHub Farm is installed and is this installation's print farm. Add your printers to it: open the farm at /farm of the hub's name, sign in as akadmin, and add each printer by its address. A Bambu Lab printer also needs LAN mode on and its access code, both on the printer's screen; a Klipper printer needs only its address. Then verify.

**How it is checked:** Asks ArtisanHub Farm, with the hub's key, how many printers it has.

This is checked once the hub is running.

You can leave this step for later; the installation finishes with it listed as pending.

## Point your reverse proxy at the hub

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

## Check the hub from outside your network

Step ID: `reach.outside`

The hub is meant to be used away from home, so check that it can be reached from the internet. From a device that is not on your network (a phone with Wi-Fi off works), run the command shown, or open its address in a browser, then check here. The command carries a one-time code that expires after 30 minutes.

**How it is checked:** Asks the hub whether the one-time code arrived. Until it has, checking again shows the command.

This is checked once the hub is running.

You can leave this step for later; the installation finishes with it listed as pending.

## Connect your Spoolman

Step ID: `spoolman.connect`

The hub keeps its filament inventory in Spoolman. Give the address you open Spoolman at. The hub must be able to reach it too, so use an address that works from this machine, not localhost.

**Where:** [Spoolman installation guide](https://github.com/Donkie/Spoolman/wiki/Installation)

**You will need:**

- Spoolman address (web address, required). Include http:// and the port, for example http://192.0.2.10:7912.

**How it is checked:** Asks Spoolman's API for its version at the address followed by /api/v1/info.

This step must pass before the installation can finish.

## Connect your WooCommerce store

Step ID: `store.connect`

The hub publishes products to your store and takes its orders into the print queue. In your store's admin, open WooCommerce, Settings, Advanced, REST API, and add a key for ArtisanHub with Read/Write permission. Paste its consumer key and consumer secret here. The installer then adds the order webhook to the hub, and offers the hub's connector to put in your store's mu-plugins folder.

**Where:** [WooCommerce's guide to REST API keys](https://woocommerce.com/document/woocommerce-rest-api/)

**Download:** [The hub's connector for your store (artisanhub-connector.php)](store-connector)

**You will need:**

- Store address (web address, required). The address your shop opens at, with https://, for example https://shop.example.com.
- Consumer key (secret, kept encrypted, required). Starts with ck_.
- Consumer secret (secret, kept encrypted, required). Starts with cs_.

**How it is checked:** Asks the store's WooCommerce REST API for its system status with the key.

This step must pass before the installation can finish.

## Open your store

Step ID: `store.owner`

Choose the store administrator's password, then sign in to the store's admin.

**How it is checked:** Asks the hub to test its connection to the store.

This is checked once the hub is running.

You can leave this step for later; the installation finishes with it listed as pending.
