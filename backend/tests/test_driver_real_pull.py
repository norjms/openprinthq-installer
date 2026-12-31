"""A download that fails for a moment is tried again: a registry's short fault doesn't stop an install."""

import pytest
from docker import errors as docker_errors

from manager.driver import real
from manager.errors import InstallerError

IMAGE = "ghcr.io/example/app:1@sha256:" + "0" * 64


class _Registry:
    """Fails so many times, then works. A failed layer comes as an event, a failed manifest as an error."""

    def __init__(self, faults: int, as_event: bool) -> None:
        self.faults, self.as_event, self.tries = faults, as_event, 0

    def pull(self, repo, tag, stream=False, decode=False):
        self.tries += 1
        if self.tries > self.faults:
            return iter([{"id": "layer", "status": "Pull complete"}])
        if stream and self.as_event:
            return iter([{"error": "content descriptor: not found"}])
        raise docker_errors.NotFound("manifest: not found")


def _driver(monkeypatch, registry: _Registry) -> tuple[real.DockerDriver, list[int]]:
    waits: list[int] = []
    monkeypatch.setattr(real.time, "sleep", waits.append)
    driver = object.__new__(real.DockerDriver)
    driver._api = registry
    return driver, waits


@pytest.mark.req("V0-DRV-03")
@pytest.mark.parametrize("as_event", [True, False])
@pytest.mark.parametrize("progress", [None, lambda done, total: None])
def test_a_pull_that_fails_for_a_moment_is_tried_again(monkeypatch, as_event, progress):
    registry = _Registry(2, as_event)
    driver, waits = _driver(monkeypatch, registry)
    driver.pull(IMAGE, progress)
    assert registry.tries == 3
    assert waits == list(real.PULL_RETRY_SECONDS[:2])


@pytest.mark.req("V0-DRV-03")
def test_a_pull_that_keeps_failing_says_so(monkeypatch):
    registry = _Registry(99, True)
    driver, waits = _driver(monkeypatch, registry)
    with pytest.raises(InstallerError) as excinfo:
        driver.pull(IMAGE, lambda done, total: None)
    assert excinfo.value.code == "DRIVER_PULL_FAILED"
    assert registry.tries == len(real.PULL_RETRY_SECONDS) + 1
    assert waits == list(real.PULL_RETRY_SECONDS)
