"""v1 end to end for the hub's front door: NPMplus getting a public certificate from a throwaway ACME server
(V1-PROXY-04), and the generated configuration working in real Caddy, nginx and Traefik (V1-PROXY-02).

The ACME server is Pebble, Let's Encrypt's test server, on the stack network; NPMplus is pointed at it
through the manager's ACME setting. No real certificate authority is ever contacted. Pebble is told to
treat every challenge as passed, because a test machine cannot be reached from the internet; the request,
order and issue of the certificate are still real.
"""

import json
import socket
import ssl
import time

import pytest
from cryptography import x509
from cryptography.x509.oid import NameOID

from manager import proxyconf, tls
from manager.apply.engine import network_name, teardown
from manager.config import Settings
from manager.driver.base import ContainerSpec, Mount, install_labels
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.plan import Farm
from manager.preflight import PROBE_IMAGE

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()

# Test-only images, pinned like everything else.
PEBBLE_IMAGE = "ghcr.io/letsencrypt/pebble:latest@sha256:ddf230642b1a584f519f32e347de1b05a6e4c1f6c35c1863b33effeab5f78199"  # noqa: E501
CADDY_IMAGE = "caddy:2-alpine@sha256:78bd35025c7ba85961dd149ae670315129954e77abe2383ac47c89106b35ade9"
NGINX_IMAGE = "nginx:1.27-alpine@sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10"
TRAEFIK_IMAGE = "traefik:v3.6@sha256:31267173a15b4944e797a76ffd9c419707c8d8b32fe5b610f80cd0cfa05f372d"


def _pull(driver, image):
    if not driver.image_present(image):
        driver.pull(image)


def _install(tmp_path, driver, install_id, away, host, proxy, **settings):
    data = tmp_path / "data"
    data.mkdir()
    installer = Installer(
        Settings(
            bind="127.0.0.1", port=18367, data_dir=data, self_container=ME, resume_apply=False, **settings
        ),
        driver_factory=lambda: driver,
        apply_overrides={"wait_seconds": 300},
    )
    state = installer.load()
    state.install_id = install_id
    installer.save(state)
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.LEGACY_FARM, "Front door workshop")
    installer.answer_access(away, host)
    installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="skip"),
            "proxy": proxy,
            "auth": ComponentChoice(choice="need"),
        }
    )
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
    return installer


def _served_certificate(host: str, address: str | None = None) -> x509.Certificate:
    """The certificate served for ``host``, asking ``address`` (the managed proxy itself) when given, so a
    public name is not answered by whatever its public address leads to."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with socket.create_connection((address or host, 443), timeout=10) as raw:
        with context.wrap_socket(raw, server_hostname=host) as wrapped:
            der = wrapped.getpeercert(binary_form=True)
    return x509.load_der_x509_certificate(der)


@pytest.fixture
def cleanup(docker_driver, e2e_install_id):
    yield
    teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))


@pytest.mark.req("V1-PROXY-04")
def test_npmplus_gets_the_hubs_public_certificate_by_acme_from_a_throwaway_server(
    docker_driver, e2e_install_id, tmp_path, cleanup
):
    labels = install_labels(e2e_install_id)
    # The stack network is made first so the ACME server can be on it; apply finds it and carries on.
    net = f"ahi-{e2e_install_id}-net"
    docker_driver.create_network(net, labels)
    _pull(docker_driver, PEBBLE_IMAGE)
    pebble = ContainerSpec(
        name=f"ahi-{e2e_install_id}-test-pebble",
        image=PEBBLE_IMAGE,
        env=(("PEBBLE_VA_ALWAYS_VALID", "1"), ("PEBBLE_VA_NOSLEEP", "1")),
        network=net,
        aliases=("pebble",),
        labels=tuple(labels.items()),
        restart="no",
    )
    docker_driver.create_container(pebble)
    docker_driver.start(pebble.name)

    host = "hub.pebble.example.test"
    installer = _install(
        tmp_path,
        docker_driver,
        e2e_install_id,
        away=True,
        host=host,
        proxy=ComponentChoice(choice="need"),
        acme_server="https://pebble:14000/dir",
        acme_server_tls_verify=False,
    )
    assert network_name(installer.load().plan) == net
    cert = _served_certificate(host)
    issuer = cert.issuer.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
    assert "Pebble" in issuer, issuer
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == [host]


# An existing proxy, with the configuration the installer generates for it.


def _write_files(driver, volume, labels, files: dict[str, str]):
    """Put files in a volume with a one-shot container, since the manager has no host folder to share."""
    env = tuple((f"F{i}", content) for i, content in enumerate(files.values()))
    script = " && ".join(f'printf "%s" "$F{i}" > /out/{name}' for i, name in enumerate(files))
    helper = ContainerSpec(
        name=f"{volume}-writer",
        image=PROBE_IMAGE,
        command=("sh", "-c", script),
        env=env,
        mounts=(Mount(volume=volume, target="/out"),),
        labels=tuple(labels.items()),
        restart="no",
    )
    _pull(driver, PROBE_IMAGE)
    driver.create_volume(volume, labels)
    driver.create_container(helper)
    driver.start(helper.name)
    assert driver.wait(helper.name, timeout=60) == 0, driver.logs(helper.name)
    driver.remove(helper.name)


def _proxy_spec(kind, plan, prefix, labels, volume):
    # The proxy answers for every name it serves: the hub's and Authentik's.
    common = {
        "network": network_name(plan),
        "aliases": tuple(sorted(set(plan.hostnames.values()))),
        "labels": tuple(labels.items()),
        "restart": "no",
    }
    if kind == "caddy":
        return ContainerSpec(
            name=f"{prefix}-caddy", image=CADDY_IMAGE, mounts=(Mount(volume, "/etc/caddy"),), **common
        )
    if kind == "nginx":
        return ContainerSpec(
            name=f"{prefix}-nginx", image=NGINX_IMAGE, mounts=(Mount(volume, "/etc/nginx/conf.d"),), **common
        )
    return ContainerSpec(
        name=f"{prefix}-traefik",
        image=TRAEFIK_IMAGE,
        command=(
            "--entrypoints.websecure.address=:443",
            "--providers.file.directory=/etc/traefik/dynamic",
        ),
        mounts=(Mount(volume, "/etc/traefik/dynamic"),),
        **common,
    )


def _config_files(kind, plan):
    text = proxyconf.render(kind, plan)
    if kind == "caddy":
        return {"Caddyfile": text}
    if kind == "traefik":
        return {"artisanhub.yml": text}
    # nginx: the configuration names certificate files for the user to supply; the test supplies its own.
    names = tls.lan_hostnames(plan)
    ca_cert, ca_key = tls.create_ca("e2e", names)
    cert, key = tls.issue(ca_cert, ca_key, names)
    text = text.replace("/etc/ssl/artisanhub/", "/etc/nginx/conf.d/")
    return {"artisanhub.conf": text, "fullchain.pem": cert + ca_cert, "privkey.pem": key}


@pytest.mark.req("V1-PROXY-02")
def test_the_generated_configuration_works_in_caddy_nginx_and_traefik(
    docker_driver, e2e_install_id, tmp_path, cleanup
):
    host = "hub.adopt.example.test"
    installer = _install(
        tmp_path,
        docker_driver,
        e2e_install_id,
        away=False,
        host=host,
        # The proxies run beside the hub on its network here, so they reach it by name; a real one would
        # use this machine's port 18081.
        proxy=ComponentChoice(
            choice="have",
            hub_port=18081,
            upstream="http://hub:8080",
            auth_port=19081,
            auth_upstream="http://authentik-server:9000",
        ),
    )
    plan = installer.load().plan
    labels = install_labels(e2e_install_id)
    for image in (CADDY_IMAGE, NGINX_IMAGE, TRAEFIK_IMAGE):
        _pull(docker_driver, image)
    results = {}
    for kind in ("caddy", "nginx", "traefik"):
        prefix = f"ahi-{e2e_install_id}-test"
        volume = f"{prefix}-{kind}-config"
        _write_files(docker_driver, volume, labels, _config_files(kind, plan))
        spec = _proxy_spec(kind, plan, prefix, labels, volume)
        docker_driver.create_container(spec)
        docker_driver.start(spec.name)
        deadline = time.monotonic() + 60
        while True:
            result = installer.verify_step("proxy.adopt", {})["steps"][0]["result"]
            if result["status"] == "passed" or time.monotonic() > deadline:
                break
            time.sleep(2)
        results[kind] = result
        if result["status"] != "passed":
            print(kind, docker_driver.logs(spec.name, tail=40))
        docker_driver.remove(spec.name)
        docker_driver.remove_volume(volume)
    for kind, result in results.items():
        assert result["status"] == "passed", (kind, result)
        # Each test proxy uses a certificate this machine does not trust, which the check reports.
        assert result["warning"]["code"] == "PROXY_TLS_UNTRUSTED", (kind, result)
