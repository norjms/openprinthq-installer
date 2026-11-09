# artisan-hub-installer

The ArtisanHub installer and control plane. **Private and closed source.**

A mastercontainer that interviews the user, pulls and configures the stack, then stays running to
handle updates, backups and restores.

Read these in `norjms/artisan-hub-master` before writing code:

- `PROJECT_INSTRUCTIONS.md`, authoritative. The architecture invariants are settled product decisions.
- `REPO_RULES.md`, git and publishing rules.
- `docs/installer-decision-log.md`, 71 decisions with rationale.
- `docs/installer-v0-kickoff.md`, the v0 brief. Start there.

The hub is open source under AGPL-3.0 and must never depend on this repository to function. The
connection and setup API lives in the hub; this installer calls it from outside, never the reverse.
