# Removing OpenPrintHQ from a machine

There is no button for this. Everything the installer made carries the label `artisanhub.managed`, so a few commands
take it away and leave every other program on the machine alone. Run them on the machine itself.

## Before you start

- **Want to keep anything?** Make a backup first: `/manage`, Backups, Back up now. It holds the databases, the settings
  and the model files, and restores on another machine. The backups are not touched by anything below.
- **A store that the installer runs** goes too, with its orders and customers.
- **Nothing should be printing.** A printer finishes its print by itself, but nobody watches it any more.

## 1. Stop and remove the programs, and keep the data

```sh
docker rm -f artisanhub-manager
docker ps -aq --filter label=artisanhub.managed=true | xargs -r docker rm -f
docker network ls -q --filter label=artisanhub.managed=true | xargs -r docker network rm
```

The first line comes first: the manager would start desktops again.

Your data is still in Docker's volumes. To come back, start the installer again with the command in
[running-the-manager.md](running-the-manager.md), sign in and press **Apply the update**: it puts every
program back, with the data as it was.

## 2. Delete the data

This cannot be undone. Models, orders, printers, people, spools and the store are gone after it, unless you have a backup.

```sh
docker volume ls -q --filter label=artisanhub.managed=true
```

shows what goes. Then:

```sh
docker volume ls -q --filter label=artisanhub.managed=true | xargs -r docker volume rm
docker volume rm artisanhub-manager
```

## 3. Free the disk space of the programs

```sh
docker image prune -a
```

Docker asks first. It removes every image that no container uses, those of other programs you have stopped and removed
too; they are downloaded again when needed.

## What stays

- **The backups**, in the folder, bucket or server you chose. Delete them there when you are sure.
- **Outside the machine:** the DNS names, a Cloudflare Tunnel, ports you opened on your router, and in a store of your own
  the hub's REST key, webhooks and add-on.
- **Printers:** each one keeps its own settings. A Bambu Lab printer in LAN mode stays in LAN mode.
- **Docker itself.**
