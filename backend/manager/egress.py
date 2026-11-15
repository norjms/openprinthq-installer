"""Internet for the OrcaSlicer desktops: public addresses only, and nothing when anything is missing
(V2-ORCA-13).

A desktop stays on its internal network, which has no route out of the machine (V2-ORCA-06). Beside the proxy,
one more container joins every desktop network: the router, ``ahi-<install>-orcaslicer-orcaslicer-egress``,
from the desktop's own image (which carries nftables and iproute2), whose way out is a network of its own,
``ahi-<install>-orcaslicer-egress-net``, not internal and with nothing else on it. It has NET_ADMIN and
nothing more, forwards with nftables rules it loads before anything else (``ROUTER_SCRIPT``), and refuses to
forward to any address in ``BLOCKED_V4``, anything IPv6, and anything coming in from its way out; what it
does forward leaves with the router's address. It serves nothing and answers nothing.

A desktop uses the router only once the manager has set it up (``desktop_script``), through a privileged
``docker exec`` that the desktop's own processes never get: rules in the desktop's own network namespace
first (drop ``BLOCKED_V4`` and IPv6 but for its own network and loopback), then the default route through the
router, the hub's name pinned to the proxy in ``/etc/hosts``, and public resolvers in ``/etc/resolv.conf``
with a marker. The manager checks for that marker and the route at every desktop start and every minute,
and does it again when either is missing, as after the desktop or Docker restarts.

Why it fails closed: a desktop starts with no route out (its network is internal), so until the manager has
loaded its rules nothing leaves; the route is set by the same script after the rules, and only once the
router's own rules are seen loaded. If the router loses its rules (a restart), the desktop's own rules still
drop every private address; if the desktop restarts, its route is gone and nothing leaves until the manager
puts it back. Nothing in this depends on rules on the host, so a reboot cannot leave anything open.

This module is pure (scripts and checks); manager.desktops runs them.
"""

import hashlib
import ipaddress
import socket
from collections.abc import Iterable

TABLE = "ahi_egress"
MARK = "# ahi-egress"
# Bumped when the desktop's script changes, so every desktop is set up again.
SCRIPT_VERSION = "2"
# Public resolvers: the machine's own are on its network, which a desktop must not reach.
RESOLVERS = ("1.1.1.1", "9.9.9.9")
# Every address that is not the public internet: this-network, private, CGNAT, loopback, link-local, the
# IETF and documentation ranges, benchmarking, multicast and the reserved rest. IPv6 is refused whole.
_RANGES = (
    ((0, 0, 0, 0), 8),
    ((10, 0, 0, 0), 8),
    ((100, 64, 0, 0), 10),
    ((127, 0, 0, 0), 8),
    ((169, 254, 0, 0), 16),
    ((172, 16, 0, 0), 12),
    ((192, 0, 0, 0), 24),
    ((192, 0, 2, 0), 24),
    ((192, 168, 0, 0), 16),
    ((198, 18, 0, 0), 15),
    ((198, 51, 100, 0), 24),
    ((203, 0, 113, 0), 24),
    ((224, 0, 0, 0), 3),
)
BLOCKED_V4 = tuple(f"{'.'.join(map(str, address))}/{bits}" for address, bits in _RANGES)
_BLOCKED_NETS = tuple(ipaddress.ip_network(n) for n in BLOCKED_V4)
# What a desktop tells about itself, read without privileges: its routes, then its resolver file.
CHECK = ("sh", "-c", "cat /proc/net/route; echo @@; cat /etc/resolv.conf")


def is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.version == 4 and not any(ip in net for net in _BLOCKED_NETS)


def _elements(extra: Iterable[str] = ()) -> str:
    return ", ".join([*BLOCKED_V4, *(f"{a}/32" for a in sorted(set(extra)) if is_public(a))])


ROUTER_SCRIPT = f"""set -eu
eg=$(ip -o route show default | awk '{{print $5; exit}}')
[ -n "$eg" ] || {{ echo "the router has no way out" >&2; exit 1; }}
nft -f - <<NFT
table inet {TABLE}
delete table inet {TABLE}
table inet {TABLE} {{
  set blocked {{ type ipv4_addr; flags interval; elements = {{ {_elements()} }} }}
  chain input {{ type filter hook input priority filter; policy drop; iifname "lo" accept; ct state established,related accept; }}
  chain forward {{ type filter hook forward priority filter; policy drop; ct state established,related accept; iifname "$eg" drop; meta nfproto ipv6 drop; ip daddr @blocked drop; oifname "$eg" accept; }}
  chain postrouting {{ type nat hook postrouting priority srcnat; policy accept; oifname "$eg" masquerade; }}
}}
NFT
echo "egress rules in place, out through $eg"
trap 'exit 0' TERM INT
while :; do sleep 3600 & wait $!; done
"""  # noqa: E501
# The router's rules are there: what the manager asks before giving any desktop a route.
ROUTER_READY = ("nft", "list", "table", "inet", TABLE)


# ArtisanHub Link's printers (B46): the range the Link server gives them, reached from a desktop through the
# Link server on the desktop's network, and their names there.
LINK_PREFIX = "198.18.0.0/15"
_NAME = __import__("re").compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")


def fingerprint(
    subnet: str,
    router: str,
    hub: str,
    proxy: str,
    extra: Iterable[str],
    link: str = "",
    printers: Iterable[tuple[str, str]] = (),
) -> str:
    named = [f"{n}={a}" for n, a in sorted(set(printers))]
    body = "|".join([SCRIPT_VERSION, subnet, router, hub, proxy, *sorted(set(extra)), link, *named])
    return hashlib.sha256(body.encode()).hexdigest()[:12]


def desktop_script(
    subnet: str,
    router: str,
    hub: str,
    proxy: str,
    extra: Iterable[str],
    link: str = "",
    printers: Iterable[tuple[str, str]] = (),
) -> str:
    """Run as root with privileges, in the desktop: its rules, then its routes, its hosts, its resolvers. With
    ArtisanHub Link (B46), the desktop reaches Link's printers through the Link server, which it may reach for
    nothing else, and knows each printer by its name."""
    for value in (router, proxy):
        ipaddress.ip_address(value)
    ipaddress.ip_network(subnet)
    if not hub or any(c.isspace() or c in "'\"\\$`;" for c in hub):
        raise ValueError(f"unexpected host name {hub!r}")
    printers = sorted(set(printers))
    if link:
        ipaddress.ip_address(link)
    for name, address in printers:
        if ipaddress.ip_address(address) not in ipaddress.ip_network(LINK_PREFIX) or not _NAME.match(name):
            raise ValueError(f"unexpected printer {name!r} at {address!r}")
    mark = f"{MARK} {fingerprint(subnet, router, hub, proxy, extra, link, printers)}"
    # The Link server's own ports are not the desktop's business; Link's printers are, through it.
    to_link = f"ip daddr {link} drop; " if link else ""
    via_link = f"ip daddr {LINK_PREFIX} accept; " if link else ""
    route = f"ip route replace {LINK_PREFIX} via {link}\n" if link else ""
    named = "".join(f"echo '{address} {name} {MARK}'; " for name, address in printers)
    resolvers = "".join(f"nameserver {r}\\n" for r in RESOLVERS)
    return f"""set -eu
nft -f - <<'NFT'
table inet {TABLE}
delete table inet {TABLE}
table inet {TABLE} {{
  set blocked {{ type ipv4_addr; flags interval; elements = {{ {_elements(extra)} }} }}
  chain output {{ type filter hook output priority filter; policy accept; oifname "lo" accept; {to_link}ip daddr {subnet} accept; {via_link}meta nfproto ipv6 drop; ip daddr @blocked drop; }}
}}
NFT
ip route replace default via {router}
{route}{{ grep -v '{MARK}' /etc/hosts || true; echo '{proxy} {hub} {MARK}'; {named}}} > /tmp/.ahi-hosts
cat /tmp/.ahi-hosts > /etc/hosts
rm -f /tmp/.ahi-hosts
printf '{resolvers}options edns0\\n{mark}\\n' > /etc/resolv.conf
"""  # noqa: E501


def gateway_hex(address: str) -> str:
    """An IPv4 address as /proc/net/route writes a gateway."""
    return f"{int.from_bytes(socket.inet_aton(address), 'little'):08X}"


def in_place(
    text: str,
    router: str,
    subnet: str,
    hub: str,
    proxy: str,
    extra: Iterable[str],
    link: str = "",
    printers: Iterable[tuple[str, str]] = (),
) -> bool:
    """Whether the desktop's route goes through the router and its resolver file has today's marker."""
    routes, _, resolv = text.partition("@@")
    want = gateway_hex(router)
    routed = False
    for line in routes.splitlines():
        fields = line.split()
        if len(fields) > 2 and fields[1] == "00000000" and fields[2].upper() == want:
            routed = True
    mark = f"{MARK} {fingerprint(subnet, router, hub, proxy, extra, link, sorted(set(printers)))}"
    return routed and any(line.strip() == mark for line in resolv.splitlines())
