"""Cloudflare (V2-CF-01 to V2-CF-04, V2-CF-07), against a fake of Cloudflare's API that keeps zones, records
and tunnels the way Cloudflare answers for them (decision 46). tests/test_v2_e2e_cloudflare.py uses the real
one."""

import json

import httpx
import pytest

from manager import cloudflare as cf
from manager import components as comp
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from tests.support.v1 import make_installer, seeded
from tests.test_v2_store import SHOP, FakeWpCli, shop

NEED = ComponentChoice(choice="need")
TOKEN = "cf-token-for-tests"
ZONE = "0123456789abcdef0123456789abcdef"
ACCOUNT = "acct1"


class FakeCloudflare:
    """Cloudflare's API for one zone, workshop.example: tokens, zones, DNS records and tunnels."""

    def __init__(self, tunnels_allowed: bool = True) -> None:
        self.records: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        # The account's tunnels by ID, their routes, and whether the token may manage them.
        self.tunnels: dict[str, dict] = {}
        self.routes: dict[str, dict] = {}
        self.tunnels_allowed = tunnels_allowed

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path.removeprefix("/client/v4"), request.method
        self.calls.append((method, path))
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"success": False, "errors": [{"code": 1000}], "result": None})
        if path == "/user/tokens/verify":
            return self._ok({"status": "active"})
        if path == "/zones":
            name = request.url.params.get("name")
            return self._ok(
                [{"id": ZONE, "name": name, "status": "active", "account": {"id": ACCOUNT}}]
                if name == "workshop.example"
                else []
            )
        if path.startswith(f"/zones/{ZONE}/dns_records"):
            rest = path.removeprefix(f"/zones/{ZONE}/dns_records").strip("/")
            if method == "GET":
                name, kind = request.url.params.get("name"), request.url.params.get("type")
                return self._ok(
                    [
                        r
                        for r in self.records.values()
                        if r["name"] == name and (not kind or r["type"] == kind)
                    ]
                )
            if method == "POST":
                body = json.loads(request.content)
                rid = f"r{len(self.records) + 1}"
                self.records[rid] = {"id": rid, **body}
                return self._ok(self.records[rid])
            if method == "PATCH":
                self.records[rest].update(json.loads(request.content))
                return self._ok(self.records[rest])
            if method == "DELETE":
                self.records.pop(rest)
                return self._ok({"id": rest})
        if path.startswith(f"/accounts/{ACCOUNT}/cfd_tunnel"):
            if not self.tunnels_allowed:
                return httpx.Response(
                    403, json={"success": False, "errors": [{"code": 10000}], "result": None}
                )
            rest = path.removeprefix(f"/accounts/{ACCOUNT}/cfd_tunnel").strip("/").split("/")
            if rest == [""] and method == "GET":
                name = request.url.params.get("name")
                return self._ok([t for t in self.tunnels.values() if not name or t["name"] == name])
            if rest == [""] and method == "POST":
                body = json.loads(request.content)
                assert body["config_src"] == "cloudflare"
                tid = f"tun{len(self.tunnels) + 1}"
                self.tunnels[tid] = {"id": tid, "name": body["name"]}
                return self._ok(self.tunnels[tid])
            if len(rest) == 2 and rest[1] == "configurations" and method == "PUT":
                self.routes[rest[0]] = json.loads(request.content)["config"]
                return self._ok({"tunnel_id": rest[0]})
            if len(rest) == 2 and rest[1] == "token":
                return self._ok(f"run-token-{rest[0]}")
            if len(rest) == 1 and method == "GET" and rest[0] in self.tunnels:
                return self._ok({"status": "inactive", **self.tunnels[rest[0]]})
        return httpx.Response(404, json={"success": False, "errors": [{"code": 7003}], "result": None})

    @staticmethod
    def _ok(result) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "errors": [], "result": result})

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


def _installer(tmp_path, fake: FakeCloudflare):
    installer, driver, hub, pg = make_installer(tmp_path)
    installer._apply_overrides.update(  # noqa: SLF001
        wp_cli=FakeWpCli(),
        cloudflare=lambda token: cf.Cloudflare(token, fake.client),
        public_ip=lambda: "203.0.113.7",
    )
    plain = installer._step_context  # noqa: SLF001

    def ctx(inst):
        base = plain(inst)
        base.http = fake.client
        return base

    installer._step_context = ctx  # noqa: SLF001
    hub.reachable.add(f"https://{SHOP}")
    return installer, driver, hub


def _answer(installer, store_choice, away=True, hub=None):
    installer.preflight(None)
    installer.answer_access(
        away, hub or ("hub.workshop.example" if away else "hub.workshop.lan"), "Test workshop"
    )
    installer.continue_preflight()
    return installer.answer_components(
        {
            "database": NEED,
            "proxy": NEED,
            "spoolman": ComponentChoice(choice="need"),
            "store": store_choice,
        }  # fmt: skip
    )


def _result(view, step_id):
    return next(s for s in view["steps"] if s["id"] == step_id)["result"]


@pytest.mark.req("V2-CF-01")
def test_the_token_is_checked_by_finding_each_names_zone_and_editing_beside_it(tmp_path):
    fake = FakeCloudflare()
    installer, *_ = _installer(tmp_path, fake)
    view = _answer(installer, shop(hostname=SHOP, store_public=True))
    step = next(s for s in view["steps"] if s["id"] == "dns.cloudflare")
    assert step["optional"] is True and "dns.cloudflare" not in view["pending"]["blocking"]
    bad = installer.verify_step("dns.cloudflare", {"token": "wrong"})
    assert _result(bad, "dns.cloudflare")["error"]["code"] == "CF_TOKEN_INVALID"
    good = installer.verify_step("dns.cloudflare", {"token": TOKEN})
    result = _result(good, "dns.cloudflare")
    assert result["status"] == "passed", result
    assert result["detail"] == f"Cloudflare manages hub.workshop.example, {SHOP}"
    # A TXT record was made and removed beside each name, and nothing was left behind.
    posts = [p for m, p in fake.calls if m == "POST"]
    deletes = [p for m, p in fake.calls if m == "DELETE"]
    assert len(posts) == 2 and len(deletes) == 2 and fake.records == {}
    plan_dns = installer.load().outputs["dns.cloudflare"]["zones"]
    assert plan_dns == f"hub.workshop.example={ZONE};{SHOP}={ZONE}"


@pytest.mark.req("V2-CF-01")
def test_a_name_outside_the_tokens_zones_is_refused(tmp_path):
    fake = FakeCloudflare()
    installer, *_ = _installer(tmp_path, fake)
    _answer(installer, ComponentChoice(choice="skip"), hub="hub.elsewhere.example")
    result = _result(installer.verify_step("dns.cloudflare", {"token": TOKEN}), "dns.cloudflare")
    assert result["error"]["code"] == "CF_ZONE_NOT_FOUND" and result["detail"] == "hub.elsewhere.example"


@pytest.mark.req("V2-CF-02", "V2-CF-03")
def test_with_cloudflare_the_records_are_made_and_certificates_proven_by_dns(tmp_path):
    fake = FakeCloudflare()
    installer, driver, _ = _installer(tmp_path, fake)
    # No name resolves yet: with Cloudflare that holds nothing up, since the proof is a DNS record.
    installer._apply_overrides["name_resolves"] = lambda name: False  # noqa: SLF001
    _answer(installer, shop(hostname=SHOP, store_public=True))
    installer.verify_step("dns.cloudflare", {"token": TOKEN})
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"].get("error")
    records = sorted((r["type"], r["name"], r["content"], r["proxied"]) for r in fake.records.values())
    # The hub's not proxied (uploads never go through Cloudflare); the storefront's proxied (decision 16).
    assert records == [("A", "hub.workshop.example", "203.0.113.7", False), ("A", SHOP, "203.0.113.7", True)]
    # Caddy proves both names with a record at Cloudflare, the token in its environment only.
    text = seeded(driver, "proxy-config")["Caddyfile"]
    assert text.count("\t\tdns cloudflare {env.CF_API_TOKEN}\n") == 2 and TOKEN not in text
    caddy_spec = next(c.spec for c in driver.containers.values() if c.spec.aliases[0] == comp.CADDY_HOST)
    assert caddy_spec.env_dict()["CF_API_TOKEN"] == TOKEN
    plan = installer.load().plan
    assert plan.components["dns"].secret_refs == {"token": comp.CLOUDFLARE_TOKEN}
    assert TOKEN not in json.dumps(view)
    # Applying again leaves the records as they are.
    from manager.apply.runner import run_apply

    calls = len(fake.calls)
    assert run_apply(plan, installer.apply_env(), None)["state"] == "done"
    assert not [m for m, _ in fake.calls[calls:] if m in ("POST", "PATCH")]


@pytest.mark.req("V2-CF-02")
def test_without_cloudflare_nothing_is_made_and_the_name_is_checked_first(tmp_path):
    fake = FakeCloudflare()
    installer, driver, _ = _installer(tmp_path, fake)
    installer._apply_overrides["name_resolves"] = lambda name: True  # noqa: SLF001
    _answer(installer, ComponentChoice(choice="skip"))
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"].get("error")
    assert fake.calls == []
    text = seeded(driver, "proxy-config")["Caddyfile"]
    # Proven over HTTP: no tls line, Caddy asks Let's Encrypt itself.
    assert "https://hub.workshop.example {\n\trequest_header -Remote-User" in text
    assert "\t@authelia" in text and "dns cloudflare" not in text


@pytest.mark.req("V2-CF-04", "V2-CF-07")
def test_the_installer_makes_the_stores_tunnel_points_its_name_there_and_runs_it(tmp_path):
    fake = FakeCloudflare()
    # An install that went direct left an A record for the store's name.
    fake.records["r0"] = {"id": "r0", "type": "A", "name": SHOP, "content": "203.0.113.7", "proxied": True}
    installer, driver, _ = _installer(tmp_path, fake)
    view = _answer(installer, shop(hostname=SHOP, store_public=True, store_tunnel=True), away=False)
    dns = next(s for s in view["steps"] if s["id"] == "dns.cloudflare")
    # With a tunnel the token is required and says what it needs; there is no tunnel to make by hand.
    assert not dns["optional"] and "Cloudflare Tunnel, Edit" in dns["explain"]
    assert "cloudflare.tunnel" not in [s["id"] for s in view["steps"]]
    assert "dns.cloudflare" in installer.view()["pending"]["blocking"]
    view = installer.verify_step("dns.cloudflare", {"token": TOKEN})
    assert _result(view, "dns.cloudflare")["status"] == "passed"
    assert "the installer makes the tunnel for " + SHOP in _result(view, "dns.cloudflare")["detail"]

    plan_view = installer.start_apply(background=False)
    phases = {p["id"]: p for p in plan_view["apply"]["phases"]}
    # The tunnel is made once, in the account of the store's domain, and routes the store's name to the store.
    plan = installer.load().plan
    assert list(fake.tunnels.values()) == [{"id": "tun1", "name": f"artisanhub-{plan.install_id}"}]
    assert fake.routes["tun1"]["ingress"] == [
        {"hostname": SHOP, "service": "http://store-wordpress:80"},
        {"service": "http_status:404"},
    ]
    # The A record went; the name is a proxied CNAME to the tunnel.
    assert [(r["type"], r["content"], r["proxied"]) for r in fake.records.values() if r["name"] == SHOP] == [
        ("CNAME", "tun1.cfargotunnel.com", True)
    ]
    # cloudflared runs with the tunnel's own token, publishes nothing, and the phase waits for its connection.
    assert phases["tunnel"]["status"] == "failed"
    assert phases["tunnel"]["error"]["code"] == "SERVICE_NOT_READY"
    name = f"ahi-{plan.install_id}-tunnel-cloudflared"
    spec = driver.containers[name].spec
    assert spec.env_dict()["TUNNEL_TOKEN"] == "run-token-tun1" and spec.ports == ()
    assert spec.command == ("tunnel", "--no-autoupdate", "run")
    driver.containers[name].logs = "INF Registered tunnel connection connIndex=0 location=ord08\n"
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    # Running again finds the same tunnel.
    assert list(fake.tunnels) == ["tun1"]
    # The store is reached through Cloudflare, so the proxy asks no one for its certificate.
    assert not comp.store_public(plan)
    assert "auto_https disable_certs" in seeded(driver, "proxy-config")["Caddyfile"]


@pytest.mark.req("V2-CF-04", "V1-PROXY-04")
def test_a_public_hub_beside_a_tunnelled_store_still_gets_its_public_certificate(tmp_path):
    """Found on the OCI beta: the installation's own certificate named the hub too, so Caddy, serving the
    tunnelled store's route from it, took the hub's name as covered and never asked Let's Encrypt."""
    from manager import tls

    fake = FakeCloudflare()
    installer, driver, _ = _installer(tmp_path, fake)
    _answer(installer, shop(hostname=SHOP, store_public=True, store_tunnel=True), away=True)
    installer.verify_step("dns.cloudflare", {"token": TOKEN})
    installer.start_apply(background=False)
    plan = installer.load().plan
    assert comp.acme_names(plan) == ["hub.workshop.example"]
    assert list(tls.describe(installer.store.load_secrets().get(tls.HUB_CERT)).names) == [SHOP]
    text = seeded(driver, "proxy-config")["Caddyfile"]
    hub_site = text.split("https://hub.workshop.example {\n")[1].split("\n}\n")[0]
    assert "dns cloudflare" in hub_site and "lan.crt" not in hub_site
    assert f"https://{SHOP} {{\n\ttls /etc/caddy/lan.crt" in text


@pytest.mark.req("V2-CF-07")
def test_a_token_that_may_not_manage_tunnels_says_what_to_add(tmp_path):
    installer, *_ = _installer(tmp_path, FakeCloudflare(tunnels_allowed=False))
    _answer(installer, shop(hostname=SHOP, store_public=True, store_tunnel=True), away=False)
    view = installer.verify_step("dns.cloudflare", {"token": TOKEN})
    assert _result(view, "dns.cloudflare")["error"]["code"] == "CF_TUNNEL_NOT_ALLOWED"
    assert "Cloudflare Tunnel, Edit" in json.dumps(_result(view, "dns.cloudflare")["error"])


@pytest.mark.req("V2-CF-07", "V2-UPDATE-01")
def test_a_tunnel_cloudflare_calls_healthy_is_connected_whatever_its_log_shows(tmp_path):
    """Found applying an update on the OCI beta: cloudflared had run for hours, its "Registered tunnel
    connection" lines far behind the requests it served, so a connected tunnel read as not connected."""
    fake = FakeCloudflare()
    installer, driver, _ = _installer(tmp_path, fake)
    _answer(installer, shop(hostname=SHOP, store_public=True, store_tunnel=True), away=True)
    installer.verify_step("dns.cloudflare", {"token": TOKEN})
    view = installer.start_apply(background=False)
    assert {p["id"]: p["status"] for p in view["apply"]["phases"]}["tunnel"] == "failed"
    plan = installer.load().plan
    driver.containers[f"ahi-{plan.install_id}-tunnel-cloudflared"].logs = "ERR Request failed\n" * 300
    fake.tunnels["tun1"]["status"] = "healthy"
    assert installer.start_apply(background=False)["apply"]["state"] == "done"


@pytest.mark.req("V2-NAME-02")
@pytest.mark.parametrize("installed", [False, True])
def test_a_corrected_name_gets_its_record_and_needs_nobody_to_make_it_first(tmp_path, installed):
    from manager import interview as iv

    fake = FakeCloudflare()
    installer, *_ = _installer(tmp_path, fake)
    installer._name_taken = lambda name: False  # noqa: SLF001
    _answer(installer, ComponentChoice(choice="skip"))
    installer.verify_step("dns.cloudflare", {"token": TOKEN})
    installer.start_apply(background=False)
    state = installer.load()
    state.stage, state.apply_failed = iv.Stage.APPLY, True
    state.installed, state.hub_setup_done = installed, True
    installer.save(state)
    installer.change_hostname("print.workshop.example", background=False)
    plan = installer.load().plan
    zones = plan.components["dns"].options["zones"]
    assert zones.startswith("print.workshop.example=") and "hub.workshop.example" not in zones
    assert any(r["name"] == "print.workshop.example" and r["type"] == "A" for r in fake.records.values())
    # A domain the token cannot see is said, and nothing changes.
    state = installer.load()
    state.stage, state.apply_failed = iv.Stage.APPLY, True
    installer.save(state)
    with pytest.raises(InstallerError) as caught:
        installer.change_hostname("print.elsewhere.example", background=False)
    assert caught.value.code == "CF_ZONE_NOT_FOUND"
    assert installer.load().hub_hostname == "print.workshop.example"
