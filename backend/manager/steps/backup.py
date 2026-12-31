"""Where backups go, and the passphrase that protects them (decision 88, V1-BACK-03)."""

import base64

from manager import archive, remote
from manager.backups import BACKUP_KEY, BACKUP_SALT, MIN_PASSPHRASE, check_folder
from manager.errors import InstallerError
from manager.steps.base import Field, StepContext, StepResult, step


@step(
    id="backup.setup",
    title="Choose where backups go",
    explain=(
        "Every night the installer backs up everything the hub needs to be rebuilt: its databases, the "
        "logins, the pictures and timelapses, and your model files, keeping the last 7 days and 4 weeks. The "
        "model files (STL, 3MF, G-code) are copied whole the first time and after that only what changed. "
        "Choose where they go: a folder on this machine, ideally on "
        "another disk or a network share mounted here, an S3-compatible bucket, or an SFTP server; and a "
        "passphrase. Backups are encrypted with the passphrase, "
        "and nobody can restore one without it, including us: keep it somewhere safe."
    ),
    collect=(
        Field(
            name="folder",
            label="Where backups go",
            help=(
                "A folder on this machine, such as /srv/artisanhub-backups (made if it does not exist); an "
                "S3-compatible bucket, such as s3://my-bucket/openprinthq, adding "
                "?endpoint=https://...&region=... for a provider other than Amazon; or an SFTP server, such "
                "as sftp://user@backup.example.com:22/openprinthq."
            ),
        ),
        Field(
            name="access_key",
            label="S3 access key",
            kind="secret",
            required=False,
            help="Only for a bucket: a key that may read, write and delete in it.",
        ),
        Field(
            name="secret_key", label="S3 secret key", kind="secret", required=False, help="Only for a bucket."
        ),
        Field(
            name="password",
            label="SFTP password",
            kind="secret",
            required=False,
            help="Only for an SFTP server.",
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
)
def setup(ctx: StepContext, values: dict[str, str]) -> StepResult:
    if ctx.driver is None or not ctx.install_id:
        return StepResult.fail("STEP_NOT_YET", "the machine's checks have to run first")
    passphrase = values["passphrase"]
    if passphrase != values["passphrase_again"]:
        return StepResult.fail("BACKUP_PASSPHRASE_MISMATCH")
    if len(passphrase) < MIN_PASSPHRASE:
        return StepResult.fail("BACKUP_PASSPHRASE_WEAK", f"{len(passphrase)} characters")
    try:
        if remote.is_remote(values["folder"]):
            needed = [r.rsplit(".", 1)[-1] for r in remote.needs(remote.parse(values["folder"]))]
            missing = [n for n in needed if not values.get(n)]
            if missing:
                return StepResult.fail("STEP_FIELD_MISSING", ", ".join(missing))
        folder = check_folder(ctx.driver(), ctx.install_id, values["folder"], ctx.secrets)  # type: ignore[arg-type]
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    salt = archive.new_salt()
    ctx.secrets.put(BACKUP_SALT, base64.b64encode(salt).decode("ascii"))
    ctx.secrets.put(BACKUP_KEY, base64.b64encode(archive.derive_key(passphrase, salt)).decode("ascii"))
    return StepResult.passed(detail=f"Backups go to {folder}", folder=folder)
