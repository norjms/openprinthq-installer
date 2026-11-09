# v1 implementation notes

What building v1 settled that the requirements left open, and why. Product-level choices are also
recorded in the decision log in `artisan-hub-master`; the numbers are given.

## Slice 1: manager, preflight, farm, database, Spoolman

### The farm is fixed from the hub's setup on (decision 93)

V1-FARM-03 refuses a farm change "once the hub holds files, jobs or spools". The hub's setup API records
the farm once and has no way to change it, so in practice the farm is fixed from the moment the hub is set
up, which is stricter than the requirement and never weaker. Before apply the farm can be changed freely.
Moving a farm later is the open item on a Legacy farm to OpenPrintHQ migration path.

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

The hub image is pinned by digest. Until artisan-hub PR #8 merges, the pin is that PR's own build. It is
private until the hub repository goes public, so CI pulls it with the job's own short-lived token
(`packages: read`), which needs the package to grant this repository read access.

### Traceability while v1 is built

The report covers v0 and v1 together. `--require` gates on the requirements done so far, by ID or prefix,
alongside v0 in full; it becomes `--require-all` when slice 3 lands.
