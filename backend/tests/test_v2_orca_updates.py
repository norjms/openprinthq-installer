"""A newer OrcaSlicer, offered on the summary, installed when the owner chooses (V2-ORCA-17). Fakes only."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import ValidationError

from manager import components as comp
from manager import orcaslicer_updates as ou
from manager.errors import InstallerError
from manager.plan.models import OrcaSlicerPins
from tests.support.v1 import FakeLldap, all_images_present, make_installer
from tests.test_v1_ophq import FakeControlPlane
from tests.test_v2_orca_people import SHARED, _ready

D = "a" * 64
S = "b" * 64
NEXT = {
    "version": "9.9.9",
    "desktop_tag": "9.9.9-ls99",
    "desktop_image": f"ghcr.io/norjms/openprinthq-orcaslicer:9.9.9-ls99@sha256:{D}",
    "slicer_image": f"ghcr.io/norjms/openprinthq-farm-slicer:9.9.9@sha256:{S}",
}
RECORD = {
    "schema": 1,
    "orcaslicer_version": "9.9.9",
    "desktop_tag": "9.9.9-ls99",
    "revision": "c" * 40,
    "desktop_image": NEXT["desktop_image"],
    "slicer_image": NEXT["slicer_image"],
}


def _installed(tmp_path):
    driver = all_images_present()
    driver.images.add(comp.ORCASLICER_DESKTOP_IMAGE)
    installer, driver, hub, _ = make_installer(tmp_path, driver=driver, auth=FakeLldap())
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    _ready(installer, SHARED)
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    return installer, driver, hub


def _offering(installer, pins=NEXT):
    installer._apply_overrides["orca_fetch"] = lambda: OrcaSlicerPins(**pins)  # noqa: SLF001


def _image(driver, alias):
    return next(
        c.spec.image for c in driver.containers.values() if c.spec.aliases and c.spec.aliases[0] == alias
    )


def _channel(release, record=None, status=200):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url == httpx.URL(ou.RELEASE_URL):
            return httpx.Response(status, json=release)
        return httpx.Response(200, json=record)

    return lambda: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


ASSET = {
    "name": "orcaslicer.json",
    "browser_download_url": ou.ASSET_PREFIX + "9.9.9-ls99-ccccccc/orcaslicer.json",
}


@pytest.mark.req("V2-ORCA-17")
def test_a_release_record_names_only_the_two_images_by_digest_at_one_version():
    assert ou.fetch(_channel({"assets": [ASSET]}, RECORD)) == OrcaSlicerPins(**NEXT)
    for bad in (
        {**RECORD, "desktop_image": f"ghcr.io/someone/else:9.9.9-ls99@sha256:{D}"},
        {**RECORD, "slicer_image": "ghcr.io/norjms/openprinthq-farm-slicer:9.9.9"},
        {**RECORD, "slicer_image": f"ghcr.io/norjms/openprinthq-farm-slicer:9.9.8@sha256:{S}"},
        {**RECORD, "desktop_tag": "9.9.8-ls99"},
        {**RECORD, "schema": 2},
    ):
        with pytest.raises(InstallerError) as exc:
            ou.fetch(_channel({"assets": [ASSET]}, bad))
        assert exc.value.code == "ORCA_CHANNEL_BAD"
    # The record only from the repository's own release downloads.
    elsewhere = {"name": "orcaslicer.json", "browser_download_url": "https://example.org/orcaslicer.json"}
    with pytest.raises(InstallerError) as exc:
        ou.fetch(_channel({"assets": [elsewhere]}, RECORD))
    assert exc.value.code == "ORCA_CHANNEL_BAD"
    with pytest.raises(InstallerError) as exc:
        ou.fetch(_channel({}, RECORD, status=503))
    assert exc.value.code == "ORCA_CHANNEL_UNREACHABLE"
    with pytest.raises(ValidationError):
        OrcaSlicerPins(**{**NEXT, "desktop_image": NEXT["desktop_image"].replace("9.9.9-ls99", "9.9.9-ls98")})


@pytest.mark.req("V2-ORCA-17")
def test_a_newer_release_is_offered_and_the_hub_told_once(tmp_path):
    installer, _, hub = _installed(tmp_path)
    running = comp.ORCASLICER_DESKTOP_IMAGE.split("@")[0].rsplit(":", 1)[1]
    view = installer.view()["orcaslicer_update"]
    assert view["running"] == running and view["offer"] is None and view["checked_at"] is None
    _offering(installer)
    view = installer.check_orcaslicer()
    assert view["offer"] == NEXT and view["checked_at"]
    assert hub.notices == [("orcaslicer", "9.9.9-ls99", True)]
    # Twice a day, and the hub hears about a version once.
    installer.check_orcaslicer(force=True)
    later = datetime.now(UTC) + timedelta(hours=13)
    installer.check_orcaslicer(now=later)
    assert hub.notices == [("orcaslicer", "9.9.9-ls99", True)]
    assert not ou.due({"checked_at": datetime.now(UTC).isoformat()})
    # A release no newer than what runs is no offer.
    _offering(
        installer,
        {
            **NEXT,
            "version": "0.0.1",
            "desktop_tag": "0.0.1-ls1",
            "desktop_image": f"ghcr.io/norjms/openprinthq-orcaslicer:0.0.1-ls1@sha256:{D}",
            "slicer_image": f"ghcr.io/norjms/openprinthq-farm-slicer:0.0.1@sha256:{S}",
        },
    )
    assert installer.check_orcaslicer(force=True)["offer"] is None


@pytest.mark.req("V2-ORCA-17")
def test_a_failed_check_is_shown_and_changes_nothing(tmp_path):
    installer, driver, hub = _installed(tmp_path)

    def down():
        raise InstallerError("ORCA_CHANNEL_UNREACHABLE", "ConnectError")

    installer._apply_overrides["orca_fetch"] = down  # noqa: SLF001
    view = installer.check_orcaslicer(force=True)
    assert view["error"]["code"] == "ORCA_CHANNEL_UNREACHABLE" and view["offer"] is None
    assert hub.notices == []
    with pytest.raises(InstallerError) as exc:
        installer.accept_orcaslicer(background=False)
    assert exc.value.code == "ORCA_UPDATE_NONE"


@pytest.mark.req("V2-ORCA-17")
def test_install_replaces_the_desktop_its_router_and_the_slicer_and_keeps_their_volumes(tmp_path):
    installer, driver, hub = _installed(tmp_path)
    volumes = set(driver.volumes)
    hub_spec = _image(driver, "hub")
    _offering(installer)
    installer.check_orcaslicer()
    view = installer.accept_orcaslicer(background=False)
    assert view["apply"]["state"] == "done" and view["stage"] == "summary"
    assert _image(driver, comp.ORCASLICER_HOST) == NEXT["desktop_image"]
    assert _image(driver, comp.ORCASLICER_EGRESS_HOST) == NEXT["desktop_image"]
    assert _image(driver, comp.OPHQ_SLICER_HOST) == NEXT["slicer_image"]
    assert _image(driver, "hub") == hub_spec
    assert volumes <= set(driver.volumes)
    assert installer.load().plan.orcaslicer == OrcaSlicerPins(**NEXT)
    assert view["orcaslicer_update"]["running"] == "9.9.9-ls99" and view["orcaslicer_update"]["offer"] is None
    assert hub.notices == [("orcaslicer", "9.9.9-ls99", True), ("orcaslicer", "9.9.9-ls99", False)]
    # Nothing left to offer, and nothing changes on the next update.
    assert installer.view()["update"] == {"ready": False, "changes": 0}


@pytest.mark.req("V2-ORCA-17")
def test_a_build_that_pins_the_same_or_newer_takes_over_from_the_recorded_pins(tmp_path):
    installer, _, _ = _installed(tmp_path)
    plan = installer.load().plan
    built = comp.ORCASLICER_DESKTOP_IMAGE.split("@")[0].rsplit(":", 1)[1]
    version = built.split("-ls")[0]
    older = OrcaSlicerPins(
        version=version, desktop_tag=built,
        desktop_image=f"ghcr.io/norjms/openprinthq-orcaslicer:{built}@sha256:{D}",
        slicer_image=f"ghcr.io/norjms/openprinthq-farm-slicer:{version}@sha256:{S}",
    )  # fmt: skip
    assert comp.orcaslicer_images(plan.model_copy(update={"orcaslicer": older})) == (
        comp.ORCASLICER_DESKTOP_IMAGE,
        comp.OPHQ_SLICER_IMAGE,
    )
    newer = OrcaSlicerPins(**NEXT)
    assert comp.orcaslicer_images(plan.model_copy(update={"orcaslicer": newer})) == (
        NEXT["desktop_image"],
        NEXT["slicer_image"],
    )
    assert comp.orcaslicer_images(plan) == (comp.ORCASLICER_DESKTOP_IMAGE, comp.OPHQ_SLICER_IMAGE)
