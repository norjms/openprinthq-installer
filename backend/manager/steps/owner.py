"""Your login (V2-OWNER-01): the person installing names their own login before anything is installed.

The installer makes it in LLDAP, so it signs in to the hub and every app behind Authelia, makes it the store's
WordPress administrator with the same username and password, and the farm's owner by its email. The password
is kept encrypted only until the install finishes, then deleted: the installer sets it and never needs it
again.
"""

import re

from manager import authelia
from manager import components as comp
from manager.steps.base import Field, StepContext, StepResult, step

USERNAME = re.compile(r"^[a-z][a-z0-9._-]{2,31}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD = 12
# Accounts the installer makes for itself, and names WordPress or LLDAP keep.
RESERVED = frozenset(
    {
        authelia.LLDAP_ADMIN,
        authelia.HUB_ACCOUNT,
        authelia.AUTHELIA_ACCOUNT,
        "administrator",
        "root",
        "store-admin",
    }
)


@step(
    id="owner.account",
    title="Your login",
    explain=(
        "Choose the login you will use for everything the installer sets up: the hub, the print farm, the "
        "model library, OrcaSlicer in the browser and the store's admin all take this username and password. "
        "The installer makes the login itself, so there is nothing to create afterwards. The password is "
        "kept "
        "encrypted on this machine only until the install finishes, then deleted."
    ),
    collect=(
        Field(
            name="username",
            label="Username",
            help="Lower-case letters, digits, dots, dashes or underscores, 3 to 32, starting with a letter.",
        ),
        Field(name="name", label="Your name", help="As people in the hub see it, such as Ada Lovelace."),
        Field(
            name="email",
            label="Your email",
            help="Where the hub, the farm and the store reach you, and where password resets go.",
        ),
        Field(
            name="password",
            label="Password",
            kind="secret",
            help=f"At least {MIN_PASSWORD} characters.",
        ),
        Field(name="password_again", label="Password again", kind="secret", keep=False),
    ),
    verify_description=(
        "Checks the username, the email address and the password, and keeps the password encrypted until the "
        "install has set it everywhere."
    ),
    deferrable=False,
)
def account(ctx: StepContext, values: dict[str, str]) -> StepResult:
    username = values["username"].strip().lower()
    email = values["email"].strip()
    name = " ".join(values["name"].split())
    if not USERNAME.match(username):
        return StepResult.fail("LOGIN_USERNAME_INVALID", username)
    if username in RESERVED:
        return StepResult.fail("LOGIN_USERNAME_RESERVED", username)
    if not EMAIL.match(email):
        return StepResult.fail("LOGIN_EMAIL_INVALID", email)
    if values["password"] != values["password_again"]:
        ctx.secrets.discard(comp.OWNER_PASSWORD)
        return StepResult.fail("LOGIN_PASSWORD_MISMATCH")
    if len(values["password"]) < MIN_PASSWORD:
        ctx.secrets.discard(comp.OWNER_PASSWORD)
        return StepResult.fail("LOGIN_PASSWORD_WEAK", f"{len(values['password'])} characters")
    return StepResult.passed(
        detail=f"The installer makes the login {username} ({email})",
        username=username,
        name=name,
        email=email,
    )
