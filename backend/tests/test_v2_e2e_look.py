"""v2 end to end for the proxy's own pages (V2-LOOK-02, V2-LOOK-03): the pinned Caddy, given the error-page
block the installer writes and its pages, answers for a hub that does not answer with the installer's page and
the status Caddy got, and with the starting page while one is in its volume. Labelled with this run's install
ID and removed afterwards.
"""

import socket
import time

import httpx
import pytest

from manager import caddy, ophq, pages
from manager import components as comp
from manager.apply.engine import teardown
from manager.driver.base import ContainerSpec, Mount, install_labels
from manager.plan import Component, Farm, Mode, Plan
from manager.preflight import PROBE_IMAGE

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()


def _seed(driver, install_id, volume, command):
    name = f"{volume}-seed"
    driver.create_container(
        ContainerSpec(
            name=name,
            image=PROBE_IMAGE,
            command=command,
            mounts=(Mount(volume=volume, target="/seed"),),
            labels=tuple(install_labels(install_id).items()),
            restart="no",
        )
    )
    driver.start(name)
    assert driver.wait(name, timeout=60) == 0
    driver.remove(name)


def _get(url):
    deadline = time.monotonic() + 60
    while True:
        try:
            return httpx.get(url, timeout=10)
        except httpx.HTTPError:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


@pytest.mark.req("V2-LOOK-02", "V2-LOOK-03")
def test_caddy_serves_the_error_and_starting_pages_for_a_hub_that_does_not_answer(
    docker_driver, e2e_install_id
):
    driver = docker_driver
    labels = install_labels(e2e_install_id)
    plan = Plan(
        install_id=e2e_install_id,
        farm=Farm.LEGACY_FARM,
        workspace_name="Front door",
        hostnames={"hub": "front"},
        components={"hub": Component(mode=Mode.MANAGED), "proxy": Component(mode=Mode.MANAGED)},
    )
    # The installer's own block, in a plain HTTP site whose hub is never there.
    block = caddy._error_pages(plan, "front")
    caddyfile = f"{{\n\tadmin off\n}}\nhttp://front {{\n\treverse_proxy nohub:8080\n{block}}}\n"
    net = f"ahi-{e2e_install_id}-look"
    volume = f"ahi-{e2e_install_id}-look-config"
    name = f"ahi-{e2e_install_id}-look-caddy"
    for image in (PROBE_IMAGE, comp.CADDY_IMAGE):
        if not driver.image_present(image):
            driver.pull(image)
    try:
        driver.create_network(net, labels)
        driver.create_volume(volume, labels)
        _seed(driver, e2e_install_id, volume,
              ophq.seed_files({"Caddyfile": caddyfile, pages.ERROR_PAGE: pages.error_page()}))  # fmt: skip
        driver.create_container(
            ContainerSpec(
                name=name,
                image=comp.CADDY_IMAGE,
                network=net,
                aliases=("front",),
                mounts=(Mount(volume=volume, target="/etc/caddy"),),
                labels=tuple(labels.items()),
            )
        )
        driver.start(name)
        driver.connect(net, ME)

        answer = _get("http://front/any/path")
        assert answer.status_code == 502, driver.logs(name)
        assert "The hub is not answering" in answer.text
        assert "502,\nfront," in answer.text
        assert 'href="http://front:18367/"' in answer.text  # a name used at home
        assert answer.headers["cache-control"] == "no-store"
        assert "{{" not in answer.text

        journal = {
            "state": "running",
            "phases": [{"id": "database", "status": "done"}, {"id": "hub", "status": "running"}],
        }  # noqa: E501
        _seed(driver, e2e_install_id, volume, pages.write_command(pages.starting_page(plan, journal)))
        answer = _get("http://front/")
        assert answer.status_code == 503
        assert (
            "Starting up" in answer.text
            and '<span>Hub</span><span class="chip live">Starting</span>' in answer.text
        )

        _seed(driver, e2e_install_id, volume, pages.clear_command())
        answer = _get("http://front/")
        assert answer.status_code == 502 and "The hub is not answering" in answer.text
    finally:
        teardown(e2e_install_id, driver, remove_data=True, detach=(ME,))
