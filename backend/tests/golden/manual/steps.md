# Manual setup guide

Generated from the ArtisanHub installer's step definitions. Each section is one step the installer performs or checks for you; this guide is how to do the same by hand.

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
