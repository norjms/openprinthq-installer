"""The installation's public names in DNS, with Cloudflare (V2-CF-01, V2-CF-04).

``dns.cloudflare`` takes a Cloudflare API token that may edit DNS, finds the zone of each public name and
proves the token may edit it. Left alone, the installer makes no records and shows them to copy instead
(V2-CF-02). ``cloudflare.tunnel`` takes the token of a tunnel the owner made in Cloudflare, for a store behind
a router that cannot forward ports.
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
        "zones of your names, and paste it here. Not at Cloudflare? Skip this: the summary lists the records "
        "to add yourself."
    ),
    act=Act(link=cf.TOKEN_PAGE, link_label="Cloudflare API tokens"),
    collect=(
        Field(
            name="token",
            label="Cloudflare API token",
            kind="secret",
            help="Zone, DNS, Edit, for the zones of your names. It is kept only on this machine.",
        ),
    ),
    verify_description=(
        "Checks the token with Cloudflare, finds the zone of each public name, and makes and removes a TXT "
        "record beside each one."
    ),
    optional=True,
)
def cloudflare_token(ctx: StepContext, values: dict[str, str]) -> StepResult:
    names = list(ctx.public_names)
    if not names:
        return StepResult.fail(
            "CF_NO_PUBLIC_NAMES", "nothing in this installation is reached from the internet"
        )
    api = cf.Cloudflare(values["token"].strip(), ctx.http)
    zones = []
    try:
        api.verify()
        for name in names:
            zone_id, zone = api.zone_for(name)
            api.check_edit(zone_id, name)
            zones.append(f"{name}={zone_id}")
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    return StepResult.passed(detail=f"Cloudflare manages {', '.join(names)}", zones=";".join(zones))


@step(
    id="cloudflare.tunnel",
    title="Connect your store through a Cloudflare Tunnel",
    explain=(
        "Your router cannot forward ports to this machine, so customers reach the store through a Cloudflare "
        "Tunnel. In Cloudflare Zero Trust, open Networks, Tunnels, create a tunnel of the cloudflared type, "
        "and add a public hostname for the store's name with the service HTTP and the address "
        "store-wordpress:80. Then copy the tunnel's token, the long value after --token in the command "
        "Cloudflare shows, and paste it here. The installer runs cloudflared with it."
    ),
    act=Act(link=cf.TUNNEL_PAGE, link_label="Cloudflare Zero Trust"),
    collect=(Field(name="token", label="Tunnel token", kind="secret"),),
    verify_description=(
        "Reads the tunnel's account and ID from the token and, with a Cloudflare API token, asks Cloudflare "
        "for that tunnel."
    ),
    deferrable=False,
)
def tunnel(ctx: StepContext, values: dict[str, str]) -> StepResult:
    try:
        account, tunnel_id = cf.tunnel_parts(values["token"])
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    if ctx.secrets.has("secret:dns.cloudflare.token"):
        try:
            found = cf.Cloudflare(ctx.secrets.get("secret:dns.cloudflare.token"), ctx.http).tunnel(
                account, tunnel_id
            )
        except InstallerError as exc:
            return StepResult.fail(exc.code, exc.detail)
        if not found:
            return StepResult.fail("CF_TUNNEL_NOT_FOUND", tunnel_id)
        return StepResult.passed(detail=f"Tunnel {found.get('name') or tunnel_id}", tunnel=tunnel_id)
    return StepResult.passed(detail=f"Tunnel {tunnel_id}", tunnel=tunnel_id)
