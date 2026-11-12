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
        monotonic=lambda: 0.0,  # checks that take no time: the sleeps alone
        poll_seconds=2,
    )
    waits: list[dict] = []

    def report(fraction, detail, wait=None):
        reports.append((fraction, detail))
        waits.append(wait)

    env.report = report
    tries = {"n": 0}

    def check():
        tries["n"] += 1
        if tries["n"] < 4:
            raise InstallerError("SERVICE_NOT_READY", "not yet")

    runner._wait(env, "the hub", check)  # noqa: SLF001
    assert [f for f, _ in reports] == [0.0, 0.2, 0.4]
    assert reports[-1][1] == "Waiting for the hub to be ready: 4 s so far, up to 10 s"
    # The screen counts on from these between reports (B20).
    assert waits[-1] == {"what": "the hub", "waited": 4.0, "limit": 10}


@pytest.mark.req("V1-UI-06")
def test_a_wait_counts_the_time_its_checks_take_not_only_the_sleeps():
    """B20: checks that take 5 s each make a wait of 20 s give up after about 20 s of real time, not ten
    tries later, and the line says the real seconds."""
    now = {"t": 1000.0}
    reports: list[str] = []
    env = runner.ApplyEnv(
        driver=all_images_present(),
        secrets=None,  # type: ignore[arg-type]
        save_secrets=lambda s: None,
        save_journal=lambda j: None,
        sleep=lambda s: now.__setitem__("t", now["t"] + s),
        monotonic=lambda: now["t"],
        wait_seconds=20,
        poll_seconds=2,
    )
    env.report = lambda fraction, detail, wait=None: reports.append(detail)

    def slow_check():
        now["t"] += 5
        raise InstallerError("SERVICE_NOT_READY", "not yet")

    with pytest.raises(InstallerError) as failed:
        runner._wait(env, "the store", slow_check)  # noqa: SLF001
    assert failed.value.code == "SERVICE_NOT_READY"
    assert reports == [f"Waiting for the store to be ready: {n} s so far, up to 20 s" for n in (5, 12, 19)]
    assert now["t"] - 1000.0 == 4 * 5 + 3 * 2  # gives up on the fourth check, at 26 s of real time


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
