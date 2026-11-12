"""ArtisanHub Farm's printer catalog, loaded on every apply of the farm (B23, V2-FARM-01). Fakes only."""

import pytest

from manager import components as comp
from manager import farm_catalog
from manager.interview import ComponentChoice
from manager.plan import Farm
from tests.support.v1 import FakeLldap, make_installer
from tests.test_v1_ophq import FakeControlPlane

NEED = ComponentChoice(choice="need")


def _install(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path, auth=FakeLldap())
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.OPENPRINTHQ, "Catalog workshop")
    installer.answer_access(False, "hub.workshop.lan")
    installer.answer_components(
        {"database": NEED, "proxy": NEED, "spoolman": NEED, "openprinthq": ComponentChoice(choice="need")}
    )
    return installer, pg


@pytest.mark.req("V2-FARM-01")
def test_the_shipped_catalog_is_the_farms_whole_and_names_its_commit():
    text = farm_catalog.text()
    assert len(farm_catalog.source_commit()) == 40
    assert "CREATE TABLE IF NOT EXISTS ctl_printer_type" in text
    assert text.splitlines()[1].startswith("-- OpenPrintHQ control-command framework")
    # One transaction, run whole: its own BEGIN and COMMIT, and semicolons inside its G-code strings.
    assert "\nBEGIN;" in text and text.rstrip().endswith("COMMIT;")
    assert text.count("INSERT INTO ctl_printer_type") >= 1


@pytest.mark.req("V2-FARM-01")
def test_applying_the_farm_loads_it_into_the_engines_database_as_the_farms_role(tmp_path):
    installer, pg = _install(tmp_path)
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    # Whole, in one call, as the farm's role (whose tables the engine reads), into the engine's database.
    assert [(u, d) for u, d, _ in pg.scripts] == [(comp.OPHQ_DB_USER, comp.OPHQ_ENGINE_DB)]
    assert pg.scripts[0][2] == farm_catalog.text()
    assert "ctl_printer_type" in pg.tables[comp.OPHQ_ENGINE_DB]


@pytest.mark.req("V2-FARM-01")
def test_without_the_farm_nothing_is_loaded(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.LEGACY_FARM, "No farm here")
    installer.answer_access(False, "hub.workshop.lan")
    installer.answer_components({"database": NEED, "proxy": NEED, "spoolman": NEED})
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    assert pg.scripts == []


@pytest.mark.req("V2-FARM-01")
def test_the_copy_tool_takes_the_farms_file_and_its_commit(tmp_path):
    import farm_catalog as tool  # tools/farm_catalog.py (tools is on the path, as for orcaslicer_bump)

    farm = tmp_path / "farm"
    (farm / "db/control-framework").mkdir(parents=True)
    sql = "BEGIN;\nCREATE TABLE IF NOT EXISTS ctl_printer_type (id int);\nCOMMIT;\n"
    (farm / "db/control-framework/ctl_framework.sql").write_text(sql)
    target, commit = tmp_path / "out.sql", "c" * 40
    assert tool.copy(farm, target, commit) == commit
    lines = target.read_text().splitlines()
    assert commit in lines[0] and "\n".join(lines[1:]) + "\n" == sql
    (farm / "db/control-framework/ctl_framework.sql").write_text("SELECT 1;\n")
    with pytest.raises(SystemExit):
        tool.copy(farm, target, commit)
