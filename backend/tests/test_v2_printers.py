"""Printers, added from the installer during the install and after it (B41, V2-PRINT). Fakes only."""

import json

import httpx
import pytest

from manager import components as comp
from manager import farm_printers
from manager.errors import InstallerError
from tests.test_v2_link import _install

LINK_STATUS = {
    "sites": [
        {
            "id": "a1",
            "name": "Home",
            "connected": True,
            "printers": [
                {"overlay": "198.18.0.3", "ip": "192.0.2.60", "family": "bambu", "name": "H2C",
                 "model": "O1C2", "serial": "31B8AP610800641", "online": True},
                {"overlay": "198.18.0.5", "ip": "192.0.2.37", "family": "prusalink", "name": "PrusaLink",
                 "online": True},
                {"overlay": "198.18.0.2", "ip": "192.0.2.60", "family": "bambu", "online": False},
            ],
        }
    ]
}  # fmt: skip


class FakeFarm:
    def __init__(self) -> None:
        self.printers: list[dict] = [
            {"id": 1, "name": "MK3S", "ip_address": "198.18.0.1", "connection_type": "octoprint"}
        ]
        self.posted: list[dict] = []
        self.refuse: str | None = None
        self.deleted: list[tuple[str, str]] = []
        self.refuse_delete: int | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == comp.LINK_HOST:
            return httpx.Response(200, json=LINK_STATUS)
        assert request.headers["authorization"].startswith("Bearer ophqk_")
        if request.method == "DELETE":
            prefix = "/apps/farm/api/engine/api/v1/printers/"
            assert request.url.path.startswith(prefix)
            pid = request.url.path[len(prefix) :]
            self.deleted.append((pid, request.url.params.get("delete_archives", "")))
            if self.refuse_delete:
                return httpx.Response(self.refuse_delete, json={"detail": "Cannot delete: it is printing"})
            before = len(self.printers)
            self.printers = [p for p in self.printers if str(p["id"]) != pid]
            if len(self.printers) == before:
                return httpx.Response(404, json={"detail": "Printer not found"})
            return httpx.Response(200, json={"status": "deleted"})
        assert request.url.path == "/apps/farm/api/engine/api/v1/printers/"
        if request.method == "GET":
            return httpx.Response(200, json=self.printers)
        body = json.loads(request.content)
        self.posted.append(body)
        if self.refuse:
            return httpx.Response(400, json={"detail": self.refuse})
        made = {"id": len(self.printers) + 1, "name": body["name"], "ip_address": body["ip_address"]}
        self.printers.append({**made, "connection_type": body["connection_type"]})
        return httpx.Response(200, json=made)


def _with_farm(tmp_path):
    installer, _, _ = _install(tmp_path)
    farm = FakeFarm()
    plain = installer._step_context  # noqa: SLF001

    def ctx(inst):
        base = plain(inst)
        base.http = lambda: httpx.Client(transport=httpx.MockTransport(farm))
        return base

    installer._step_context = ctx  # noqa: SLF001
    return installer, farm


@pytest.mark.req("V2-PRINT-01")
def test_the_printers_page_lists_the_farms_printers_and_those_link_sees(tmp_path):
    installer, farm = _with_farm(tmp_path)
    assert installer.view()["printers_page"] is True
    view = installer.printers_view()
    assert [p["name"] for p in view["farm"]] == ["MK3S"]
    seen = {p["address"]: p for p in view["seen"]}
    assert (
        seen["198.18.0.3"]["where"] == "at Home"
        and seen["198.18.0.3"]["found_at"] == "192.0.2.60"
        and seen["198.18.0.3"]["serial"] == "31B8AP610800641"
    )
    assert seen["198.18.0.3"]["in_farm"] is None and seen["198.18.0.3"]["can_add"] is True
    assert seen["198.18.0.5"]["kind"] == "Prusa (PrusaLink)"
    assert seen["198.18.0.3"]["model"] == "H2C"  # its announced code, O1C2, as people know it
    assert "198.18.0.2" not in seen  # the same printer's older entry, no longer answering
    farm.printers.append({"id": 9, "name": "H2C", "ip_address": "198.18.0.3"})
    assert {p["address"]: p for p in installer.printers_view()["seen"]}["198.18.0.3"]["in_farm"] == "H2C"
    assert {k["family"] for k in view["kinds"]} == {"bambu", "prusalink", "octoprint", "moonraker", "duet"}
    # What nobody has tried on a real printer says so where it is added (OPHQ-376).
    assert {k["family"] for k in view["kinds"] if k["not_tested"]} == {"octoprint", "moonraker", "duet"}


@pytest.mark.req("V2-PRINT-02")
def test_a_printer_is_added_with_only_what_its_owner_knows_and_it_is_not_kept(tmp_path, caplog):
    installer, farm = _with_farm(tmp_path)
    got = installer.add_printer(
        {"family": "bambu", "name": "H2C", "address": "198.18.0.3", "serial": "31b8ap610800641",
         "model": "O1C2", "secret": "ZQACCESS7Q9X"}
    )  # fmt: skip
    assert got["added"]["name"] == "H2C" and "ZQACCESS7Q9X" not in json.dumps(got)
    assert farm.posted[-1] == {
        "connection_type": "bambu",
        "name": "H2C",
        "ip_address": "198.18.0.3",
        "serial_number": "31B8AP610800641",
        "model": "O1C2",
        "access_code": "ZQACCESS7Q9X",
    }
    assert "ZQACCESS7Q9X" not in caplog.text
    # Nothing the manager keeps holds it: not its state, not its secret store.
    for path in installer.settings.data_dir.rglob("*"):
        if path.is_file():
            assert b"ZQACCESS7Q9X" not in path.read_bytes(), path
    # The farm's reason, when it refuses.
    farm.refuse = "could not connect to the printer"
    with pytest.raises(InstallerError) as refused:
        installer.add_printer({"family": "prusalink", "address": "198.18.0.5", "secret": "pw"})
    assert refused.value.code == "PRINTER_NOT_ADDED" and "could not connect" in refused.value.detail


@pytest.mark.req("V2-PRINT-02")
def test_what_is_wrong_is_refused_before_the_farm_is_asked(tmp_path):
    installer, farm = _with_farm(tmp_path)
    for request, code in (
        ({"family": "bambu", "address": "198.18.0.3", "secret": "1"}, "PRINTER_DETAIL_MISSING"),
        ({"family": "prusalink", "address": "198.18.0.5"}, "PRINTER_DETAIL_MISSING"),
        ({"family": "octoprint", "address": "printer; rm", "secret": "k"}, "PRINTER_ADDRESS_INVALID"),
        ({"family": "laser", "address": "192.0.2.9"}, "PRINTER_KIND_UNKNOWN"),
    ):
        with pytest.raises(InstallerError) as refused:
            installer.add_printer(request)
        assert refused.value.code == code
    assert farm.posted == []


@pytest.mark.req("V2-PRINT-03")
def test_each_kind_is_sent_with_the_farms_port_for_it():
    assert farm_printers.body("prusalink", "198.18.0.5", "MK4S", secret="pw")["moonraker_port"] == 80
    assert farm_printers.body("octoprint", "198.18.0.1", "MK3S", secret="k")["moonraker_port"] == 80
    klipper = farm_printers.body("moonraker", "192.0.2.30", "Voron")
    assert klipper["moonraker_port"] == 7125 and klipper["connection_type"] == "klipper"
    assert "moonraker_api_key" not in klipper
    assert "moonraker_port" not in farm_printers.body("bambu", "192.0.2.24", "H2D", serial="X", secret="1")


@pytest.mark.req("V2-PRINT-04")
def test_a_printer_of_any_kind_is_removed_from_the_farm_keeping_its_history(tmp_path):
    installer, farm = _with_farm(tmp_path)
    farm.printers += [
        {"id": 2, "name": "H2C", "ip_address": "198.18.0.3", "connection_type": "bambu"},
        {"id": 3, "name": "Voron", "ip_address": "192.0.2.30", "connection_type": "klipper"},
        {"id": 4, "name": "MK4S", "ip_address": "198.18.0.5", "connection_type": "prusalink"},
    ]
    # A printer Link sees that is in the farm carries the farm's id, so it can be removed from its row.
    seen = {p["address"]: p for p in installer.printers_view()["seen"]}
    assert seen["198.18.0.3"]["in_farm"] == "H2C" and seen["198.18.0.3"]["in_farm_id"] == 2
    assert seen["198.18.0.5"]["in_farm_id"] == 4
    for pid, name in ((2, "H2C"), (3, "Voron"), (4, "MK4S"), (1, "MK3S")):
        got = installer.remove_printer(pid)
        assert got["removed"]["id"] == pid and got["removed"]["name"] == name
        assert farm.deleted[-1] == (str(pid), "false")  # its print history stays in the farm
        assert pid not in [p["id"] for p in got["printers"]["farm"]]
    assert farm.printers == []
    seen = {p["address"]: p for p in installer.printers_view()["seen"]}
    assert seen["198.18.0.3"]["in_farm"] is None and seen["198.18.0.3"]["in_farm_id"] is None


@pytest.mark.req("V2-PRINT-04")
def test_a_printer_already_gone_counts_as_removed_and_a_refusal_says_why(tmp_path):
    installer, farm = _with_farm(tmp_path)
    got = installer.remove_printer(99)
    assert got["removed"]["id"] == 99 and farm.deleted == [("99", "false")]
    farm.refuse_delete = 409
    with pytest.raises(InstallerError) as refused:
        installer.remove_printer(1)
    assert refused.value.code == "PRINTER_NOT_REMOVED" and "printing" in refused.value.detail
    assert [p["id"] for p in farm.printers] == [1]
    for bad in ("x", "", None, 0, -3, "1; rm"):
        with pytest.raises(InstallerError) as refused:
            farm_printers.remove(lambda: None, None, bad)
        assert refused.value.code == "PRINTER_NOT_REMOVED"
