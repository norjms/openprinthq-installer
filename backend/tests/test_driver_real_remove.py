"""The real driver stops a container before removing it, so its processes get SIGTERM and their stop timeout.

A force remove alone kills them at once. The engine was replaced that way on every update, which cut its
camera probes off mid-session; the Bambu H2C then refused a new camera session for about two minutes.
"""

import pytest
from docker import errors as docker_errors
from requests import exceptions as requests_errors

from manager.driver.real import STOP_TIMEOUT_S, DockerDriver


class _Api:
    def __init__(self, stop_error: Exception | None = None) -> None:
        self.calls: list[tuple] = []
        self.stop_error = stop_error

    def stop(self, name, timeout):
        self.calls.append(("stop", name, timeout))
        if self.stop_error is not None:
            raise self.stop_error

    def remove_container(self, name, force, v):
        self.calls.append(("remove", name, force, v))


def _driver(api: _Api) -> DockerDriver:
    driver = object.__new__(DockerDriver)
    driver._api = api
    return driver


def test_remove_stops_the_container_first_with_the_stop_timeout():
    api = _Api()
    _driver(api).remove("ahi-x-engine")
    assert api.calls == [("stop", "ahi-x-engine", STOP_TIMEOUT_S), ("remove", "ahi-x-engine", True, True)]


@pytest.mark.parametrize(
    "error",
    [
        docker_errors.NotFound("gone"),
        docker_errors.APIError("refused"),
        requests_errors.ReadTimeout("slow"),
    ],
)
def test_remove_still_removes_when_the_stop_fails(error):
    api = _Api(stop_error=error)
    _driver(api).remove("ahi-x-engine")
    assert api.calls[-1] == ("remove", "ahi-x-engine", True, True)
