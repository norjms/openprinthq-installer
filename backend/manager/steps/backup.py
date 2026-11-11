"""Where backups go, and the passphrase that protects them (decision 88, V1-BACK-03)."""

import base64

from manager import archive
from manager.backups import BACKUP_KEY, BACKUP_SALT, MIN_PASSPHRASE, check_folder
from manager.errors import InstallerError
from manager.steps.base import Field, StepContext, StepResult, step


@step(
    id="backup.setup",
    title="Choose where backups go",
    explain=(
        "Every night the installer backs up the hub's database, Spoolman, Authentik and the hub's files to a "
        "folder on this machine, keeping the last 7 days and 4 weeks. Choose the folder, ideally on another "
        "disk or a network share mounted here, and a passphrase. Backups are encrypted with the passphrase, "
        "and nobody can restore one without it, including us: keep it somewhere safe."
    ),
    collect=(
        Field(
            name="folder",
            label="Backup folder on this machine",
            help="A full path such as /srv/artisanhub-backups. It is created if it does not exist.",
        ),
        Field(
            name="passphrase",
            label="Backup passphrase",
            kind="secret",
            keep=False,
            help=f"At least {MIN_PASSPHRASE} characters. It cannot be recovered if lost.",
        ),
        Field(name="passphrase_again", label="Backup passphrase again", kind="secret", keep=False),
    ),
    verify_description=(
        "Writes a test file to the folder from a short-lived container and removes it, then keeps a key made "
        "from the passphrase so nightly backups can run. The passphrase itself is not kept."
    ),
    after_apply=True,
)
def setup(ctx: StepContext, values: dict[str, str]) -> StepResult:
    if ctx.driver is None or not ctx.install_id:
        return StepResult.fail("STEP_NOT_YET", "the installation has to be running first")
    passphrase = values["passphrase"]
    if passphrase != values["passphrase_again"]:
        return StepResult.fail("BACKUP_PASSPHRASE_MISMATCH")
    if len(passphrase) < MIN_PASSPHRASE:
        return StepResult.fail("BACKUP_PASSPHRASE_WEAK", f"{len(passphrase)} characters")
    try:
        folder = check_folder(ctx.driver(), ctx.install_id, values["folder"])  # type: ignore[arg-type]
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    salt = archive.new_salt()
    ctx.secrets.put(BACKUP_SALT, base64.b64encode(salt).decode("ascii"))
    ctx.secrets.put(BACKUP_KEY, base64.b64encode(archive.derive_key(passphrase, salt)).decode("ascii"))
    return StepResult.passed(detail=f"Backups go to {folder}", folder=folder)
