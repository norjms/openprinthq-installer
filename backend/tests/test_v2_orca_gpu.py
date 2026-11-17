"""The OrcaSlicer desktops on the host's graphics card (V2-ORCA-16). Fakes only."""

import pytest

from manager.driver import real
from manager.driver.base import COMPONENT_LABEL, ContainerSpec
from tests.test_v2_orcaslicer import _install, _specs


@pytest.mark.req("V2-ORCA-16")
def test_without_the_setting_the_desktop_is_as_before(tmp_path, monkeypatch):
    monkeypatch.delenv("AHI_DESKTOP_GPU", raising=False)
    _, driver = _install(tmp_path)
    desktop = _specs(driver, "orcaslicer")["orcaslicer"]
    assert desktop.gpus is None
    assert "NVIDIA_DRIVER_CAPABILITIES" not in desktop.env_dict()
    # The same specification as before the setting existed, so nothing is replaced.
    plain = ContainerSpec(name="x", image="i")
    assert plain.spec_hash() == ContainerSpec(name="x", image="i", gpus=None).spec_hash()


@pytest.mark.req("V2-ORCA-16")
def test_with_the_setting_only_the_desktop_gets_the_card(tmp_path, monkeypatch):
    monkeypatch.setenv("AHI_DESKTOP_GPU", "nvidia")
    _, driver = _install(tmp_path)
    desktop = _specs(driver, "orcaslicer")["orcaslicer"]
    assert desktop.gpus == "nvidia"
    env = desktop.env_dict()
    assert env["NVIDIA_DRIVER_CAPABILITIES"] == "all" and env["NVIDIA_VISIBLE_DEVICES"] == "all"
    others = [c.spec for c in driver.containers.values() if c.spec.gpus and c.spec.aliases[0] != "orcaslicer"]
    assert others == [], "nothing else in the stack gets the card"
    assert {c.spec.label_dict().get(COMPONENT_LABEL) for c in driver.containers.values() if c.spec.gpus} == {
        "orcaslicer"
    }


@pytest.mark.req("V2-ORCA-16")
def test_an_unknown_kind_is_ignored(monkeypatch):
    from manager import gpu

    monkeypatch.setenv("AHI_DESKTOP_GPU", "amd")
    assert gpu.desktop_gpu() is None
    monkeypatch.setenv("AHI_DESKTOP_GPU", " NVIDIA ")
    assert gpu.desktop_gpu() == "nvidia"


@pytest.mark.req("V2-ORCA-16")
def test_docker_is_given_the_runtime_the_card_and_the_modeset_device():
    cfg = real._gpu_host_config("nvidia")
    assert cfg["runtime"] == "nvidia"
    (req,) = cfg["device_requests"]
    assert req["Driver"] == "nvidia" and req["Count"] == -1
    assert {"gpu", "video", "graphics"} <= set(req["Capabilities"][0])
    assert cfg["devices"] == ["/dev/nvidia-modeset:/dev/nvidia-modeset:rwm"]
    assert real._gpu_host_config(None) == {}
