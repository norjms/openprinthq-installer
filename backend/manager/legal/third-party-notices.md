# Open-source files inside the installer

The installer has its own license agreement. These files in it do not come under that agreement: each is under the
open-source license named here, and nothing in the agreement limits what that license lets you do with it.

| Files | License | Where they come from |
|---|---|---|
| `manager/farm/ctl_framework.sql` | GNU AGPL-3.0 (`agpl-3.0.txt`) | [norjms/openprinthq](https://github.com/norjms/openprinthq), `farm/db/control-framework/`, made from the source and profiles of [OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer), (C) SoftFever and the OrcaSlicer contributors. The file's first line names the exact commit. |
| `manager/store_files/` | GNU GPL-2.0 or later (`gpl-2.0.txt`) | Written for OpenPrintHQ, (C) 2026 James Norman. They run inside WordPress and WooCommerce and use their functions, so they carry WordPress's license. |

The license texts are beside this file, in the repository (`backend/manager/legal/`) and in the published image
(`/app/manager/legal/`). The files are readable in both places as they are; that is their complete source.
