"""Docker driver: the interface, an in-memory fake for tests, and the real implementation.

The real implementation is imported lazily so that importing the manager never requires the Docker
client unless something actually asks for the real driver.
"""

from manager.driver.base import (
    COMPONENT_LABEL,
    DEFAULT_RESTART,
    INSTALL_LABEL,
    MANAGED_LABEL,
    SPEC_LABEL,
    ContainerSpec,
    ContainerState,
    Driver,
    HostInfo,
    ImageInfo,
    Mount,
    NetworkState,
    VolumeState,
    install_labels,
)

__all__ = [
    "COMPONENT_LABEL",
    "DEFAULT_RESTART",
    "INSTALL_LABEL",
    "MANAGED_LABEL",
    "SPEC_LABEL",
    "ContainerSpec",
    "ContainerState",
    "Driver",
    "HostInfo",
    "ImageInfo",
    "Mount",
    "NetworkState",
    "VolumeState",
    "install_labels",
    "real_driver",
]


def real_driver(base_url: str | None = None, any_host_port: bool = False) -> Driver:
    from manager.driver.real import DockerDriver

    return DockerDriver(base_url=base_url, any_host_port=any_host_port)
