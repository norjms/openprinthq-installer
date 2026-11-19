# Names that keep the product's old name

The product is OpenPrintHQ (decision 204). It was called ArtisanHub until November 2026. The names below were
given under the old name and are stored on installations, phones, stores and saved data, where renaming them
would break something that already works (decision 209). They stay as they are. Nothing new takes the old name.

Every repository's name check (`tools/name_check.py`, `.name-check.json`) fails on the old name anywhere else.

| Name | Where it lives | What renaming it would break |
| --- | --- | --- |
| `ahi-hub-<id>-*` containers, volumes and networks | Docker on every installation | The installer finds its own containers and data by these names; every installation would need a migration. |
| `artisanhub-manager` (the installer's container and volume) | Docker on every installation | The installer's own state: the plan, the secrets, the sign-in. |
| `artisanhub.managed` labels | Docker on every installation | How the installer tells what it runs from what it does not. |
| `AHI_*` settings | The installer's and the OrcaSlicer desktop's environment | Settings saved on every installation, and in people's own start commands. |
| `ahk_` key prefix | Keys held by phones, the Clipper and the OrcaSlicer add-on | Every paired device and saved key would stop working. |
| `artisanhub-push-v1` | The encryption of alerts between hub, relay and phone | Every phone's notifications, until it is paired again. |
| `artisan_hub_*` options and `artisanhub-connector.php` | Each store's WordPress database and plugin folder | The store's connection to the hub. |
| `clipper@artisanprints.us`, and the Chrome and Edge extension IDs | The Clipper in the browser stores | The stores treat a new ID as a new add-on; nobody who has it would get an update. |
| `ahub_*` browser storage keys | People's browsers | Cached pictures and settings. |
| Published image names and tags (`ghcr.io/norjms/artisan-hub*`, `artisanhub-*`) | ghcr.io | Installations pinned by digest keep pulling them. They stay published; new builds use the new names. |

Records of what happened keep the old name too: changelogs, release notes and the decision log's history.

Not on this list, and so renamed: everything a person reads on a screen, in an email or in a document, and the
phone apps' bundle and application IDs, which change before the apps' first public release (decision 208).
