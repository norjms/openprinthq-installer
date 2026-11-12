"""The installation's public names in DNS, with Cloudflare (V2-CF-01, V2-CF-04).

``dns.cloudflare`` takes a Cloudflare API token that may edit DNS, finds the zone of each public name and
proves the token may edit it. Left alone, the installer makes no records and shows them to copy instead
(V2-CF-02). For a store reached through a Cloudflare Tunnel the step is required, and the token must also
manage the account's tunnels: the installer makes the tunnel itself (V2-CF-07).
"""

from manager import cloudflare as cf
from manager.errors import InstallerError
from manager.steps.base import Act, Field, StepContext, StepResult, step


@step(
    id="dns.cloudflare",
    title="Let the installer manage your DNS at Cloudflare",
    explain=(
        "If your domain's DNS is at Cloudflare, the installer can make the records your public names need, "
        "and get their certificates by a DNS record instead of on port 80, so no port has to be open for "
        'a certificate. In Cloudflare, create an API token from the "Edit zone DNS" template, for the '
        "zones of your names, and paste it here. If customers reach your store through a Cloudflare Tunnel, "
        "add the permission Account, Cloudflare Tunnel, Edit to the token: the installer makes the tunnel, "
        "routes the store's name to it and points its DNS record there, so there is nothing to set up in "
        "Cloudflare Zero Trust. Not at Cloudflare, and no tunnel? Skip this: the summary lists the records "
        "to add yourself."
    ),
    act=Act(link=cf.TOKEN_PAGE, link_label="Cloudflare API tokens"),
    collect=(
        Field(
            name="token",
            label="Cloudflare API token",
            kind="secret",
            help=(
                "Zone, DNS, Edit, for the zones of your names; with a tunnel, also Account, Cloudflare "
                "Tunnel, Edit. It is kept only on this machine."
            ),
        ),
    ),
    verify_description=(
        "Checks the token with Cloudflare, finds the zone of each public name, and makes and removes a TXT "
        "record beside each one. With a tunnel, also lists the account's tunnels."
    ),
    optional=True,
)
def cloudflare_token(ctx: StepContext, values: dict[str, str]) -> StepResult:
    names = list(ctx.public_names)
    tunnelled = [n for n in ctx.tunnel_names if n not in names]
    if not names and not tunnelled:
        return StepResult.fail(
            "CF_NO_PUBLIC_NAMES", "nothing in this installation is reached from the internet"
        )
    api = cf.Cloudflare(values["token"].strip(), ctx.http)
    zones, accounts = [], []
    try:
        api.verify()
        for name in names + tunnelled:
            zone = api.zone(name)
            api.check_edit(str(zone["id"]), name)
            zones.append(f"{name}={zone['id']}")
            if name in tunnelled:
                account = str((zone.get("account") or {}).get("id") or "")
                if not account:
                    return StepResult.fail("CF_TUNNEL_NOT_ALLOWED", f"no account is given for {zone['name']}")
                api.check_tunnels(account)
                accounts.append(account)
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    outputs = {"zones": ";".join(zones)}
    if accounts:
        outputs["tunnel_account"] = accounts[0]
    detail = f"Cloudflare manages {', '.join(names + tunnelled)}"
    if tunnelled:
        detail += f"; the installer makes the tunnel for {', '.join(tunnelled)}"
    return StepResult.passed(detail=detail, **outputs)
