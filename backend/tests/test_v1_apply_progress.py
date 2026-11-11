"""Each install phase reports its own progress (beta change request B10, V1-UI-06): downloads by the bytes
Docker reports, waits by the time allowed, and nothing left behind once a phase ends. Fakes only."""

import copy

import pytest

from manager.apply import runner
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from manager.plan import Farm
from tests.support.v1 import all_images_present, make_installer


@pytest.mark.req("V1-UI-06")
def test_the_download_phase_reports_each_image_and_its_bytes_and_ends_clean(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "REPORT_EVERY", 0)  # every report is written, so the test sees them all
    driver = all_images_present()
    driver.images.clear()
    installer, *_ = make_installer(tmp_path, driver=driver)
    seen: list[dict] = []
    save = installer.store.save_apply

    def record(journal):
        seen.append(copy.deepcopy(journal))
        save(journal)

    monkeypatch.setattr(installer.store, "save_apply", record)
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.OPENPRINTHQ, "Progress workshop")
    installer.answer_access(False, "hub.workshop.lan")
    installer.answer_components(
        {n: ComponentChoice(choice="need") for n in ("database", "spoolman", "auth", "proxy")}
    )
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done"

    images = [
        p["progress"]
        for j in seen
        for p in j["phases"]
        if p["id"] == "images" and p["status"] == "running" and "progress" in p
    ]
    assert images, "the download phase never reported"
    fractions = [p["fraction"] for p in images]
    assert fractions == sorted(fractions), "the bar went back"
    assert 0 < max(fractions) <= 1
    assert any(p["detail"].startswith("Downloading ") and " MB of " in p["detail"] for p in images)
    assert any(", 1 of " in p["detail"] for p in images)
    # Once done, a phase carries no progress of its own: the screen fills its bar.
    assert all("progress" not in p for p in view["apply"]["phases"])


@pytest.mark.req("V1-UI-06")
def test_a_wait_moves_through_the_time_allowed_and_says_so(tmp_path):
    reports: list[tuple[float, str]] = []
    env = runner.ApplyEnv(
        driver=all_images_present(),
        secrets=None,  # type: ignore[arg-type]
        save_secrets=lambda s: None,
        save_journal=lambda j: None,
        sleep=lambda s: None,
        wait_seconds=10,
        poll_seconds=2,
    )
    env.report = lambda fraction, detail: reports.append((fraction, detail))
    tries = {"n": 0}

    def check():
        tries["n"] += 1
        if tries["n"] < 4:
            raise InstallerError("SERVICE_NOT_READY", "not yet")

    runner._wait(env, "the hub", check)  # noqa: SLF001
    assert [f for f, _ in reports] == [0.0, 0.2, 0.4]
    assert reports[-1][1] == "Waiting for the hub to be ready: 4 s so far, up to 10 s"


@pytest.mark.req("V1-UI-06")
def test_the_journal_is_written_at_most_every_half_second_and_never_moves_back(monkeypatch):
    writes: list[float] = []
    phase: dict = {"id": "images", "status": "running"}
    journal = {"phases": [phase]}
    env = runner.ApplyEnv(
        driver=all_images_present(),
        secrets=None,  # type: ignore[arg-type]
        save_secrets=lambda s: None,
        save_journal=lambda j: writes.append(j["phases"][0]["progress"]["fraction"]),
    )
    clock = iter([100.0, 100.1, 100.2, 100.7])
    monkeypatch.setattr(runner.time, "monotonic", lambda: next(clock))
    report = runner._reporter(journal, phase, env)  # noqa: SLF001
    for fraction in (0.1, 0.3, 0.2, 0.5):
        report(fraction, "x")
    assert writes == [0.1, 0.5]
    assert phase["progress"]["fraction"] == 0.5
