"""The store's check from outside (V2-STORE-12): a store customers reach from the internet, directly or
through a Cloudflare Tunnel, is checked with a one-time code its own mu-plugin answers. Fakes only."""

from datetime import timedelta

import pytest

from tests.test_v2_store import SHOP, FakeWpCli, _answer, _installer, shop


def _step(view, step_id="reach.store"):
    return next((s for s in view["steps"] if s["id"] == step_id), None)


def _installed(tmp_path, **store):
    cli = FakeWpCli()
    installer, driver, hub = _installer(tmp_path, cli)
    installer._apply_overrides["name_resolves"] = lambda name: name == SHOP  # noqa: SLF001
    view = _answer(installer, shop(**store))
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    return installer, cli, view


@pytest.mark.req("V2-STORE-12")
def test_only_a_store_reached_from_the_internet_is_checked_from_outside(tmp_path):
    assert _step(_answer(_installer(tmp_path / "lan")[0], shop())) is None
    direct = _step(_answer(_installer(tmp_path / "direct")[0], shop(store_public=True)))
    assert direct is not None and direct["after_apply"]
    tunnel = _answer(_installer(tmp_path / "tunnel")[0], shop(store_public=True, store_tunnel=True))
    assert _step(tunnel) is not None


@pytest.mark.req("V2-STORE-12")
def test_the_store_is_checked_with_a_one_time_code_its_mu_plugin_answers(tmp_path):
    installer, cli, _ = _installed(tmp_path, store_public=True)
    step = _step(installer.verify_step("reach.store", {}))
    assert step["result"]["error"]["code"] == "REACH_NOT_SEEN"
    url = step["show"]["url"]
    assert url == f"https://{SHOP}/?artisanhub-reach={cli.reach_token}" and len(cli.reach_token) >= 32
    assert step["show"]["command"] == f"curl -fsS '{url}'"
    # Checking again before it arrives keeps the same code.
    again = _step(installer.verify_step("reach.store", {}))
    assert again["result"]["error"]["code"] == "REACH_NOT_SEEN" and again["show"]["url"] == url
    # A request from inside with an old code proves nothing.
    cli.visit("an-old-code")
    assert _step(installer.verify_step("reach.store", {}))["result"]["status"] == "failed"
    # From outside, through Cloudflare.
    cli.visit(cli.reach_token, via="cloudflare")
    step = _step(installer.verify_step("reach.store", {}))
    assert step["result"]["status"] == "passed"
    assert step["result"]["detail"].endswith("from outside your network, through Cloudflare")


@pytest.mark.req("V2-STORE-12")
def test_an_expired_code_is_replaced_and_a_direct_request_says_so(tmp_path, monkeypatch):
    installer, cli, _ = _installed(tmp_path, store_public=True)
    first = _step(installer.verify_step("reach.store", {}))["show"]["url"]
    state = installer.load()
    expired = (installer._ctx(state).clock() - timedelta(minutes=1)).isoformat()  # noqa: SLF001
    state.outputs["reach.store"]["expires_at"] = expired
    installer.save(state)
    second = _step(installer.verify_step("reach.store", {}))["show"]["url"]
    assert second != first
    cli.visit(cli.reach_token, via="direct")
    step = _step(installer.verify_step("reach.store", {}))
    assert step["result"]["detail"].endswith("from outside your network, directly")


@pytest.mark.req("V2-STORE-12", "V2-CF-05")
def test_a_reachability_checker_opens_the_address_itself(tmp_path):
    installer, cli, _ = _installed(tmp_path, store_public=True)
    asked: list[str] = []

    def checker(url: str) -> dict:
        asked.append(url)
        cli.visit(url.rsplit("=", 1)[1], via="cloudflare")
        return {"answered": True, "status": 200, "tls_valid": True}

    plain = installer._ctx  # noqa: SLF001

    def ctx(state=None, step_id=None):
        base = plain(state, step_id)
        base.reach_checker = checker
        return base

    installer._ctx = ctx  # noqa: SLF001
    step = _step(installer.verify_step("reach.store", {}))
    assert step["result"]["status"] == "passed" and asked == [
        f"https://{SHOP}/?artisanhub-reach={cli.reach_token}"
    ]


@pytest.mark.req("V2-STORE-12")
def test_a_store_behind_its_tunnel_is_not_told_to_forward_ports(tmp_path):
    from manager.errors import lookup
    from manager.steps.base import StepContext
    from manager.steps.store import _not_seen

    installer, _, _ = _installed(tmp_path, store_public=True)
    plan = installer.load().plan
    assert _not_seen(StepContext(data_dir=tmp_path), plan) == "REACH_NOT_SEEN"
    tunnelled = StepContext(data_dir=tmp_path, tunnel_names=[SHOP])
    assert _not_seen(tunnelled, plan) == "REACH_STORE_TUNNEL_NOT_SEEN"
    advice = " ".join(lookup("REACH_STORE_TUNNEL_NOT_SEEN").check)
    assert "No ports need forwarding" in advice and "router" not in advice
