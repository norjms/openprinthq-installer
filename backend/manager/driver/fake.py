"""An in-memory Driver for unit tests.

It records every call in order, returns scripted state, and can be told to fail a named call with a named
error, so failed and interrupted applies can be tested. It follows Docker's own rules where the contract
tests check them: an image must be present before create, names are unique, a volume or network in use
cannot be removed, and creating an existing volume is not an error.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace

from manager.driver.base import (
    ContainerSpec,
    ContainerState,
    Driver,
    HostInfo,
    NetworkState,
    VolumeState,
    matches,
)
from manager.errors import InstallerError

# Decides what a started container does. Return None for a long-running container, or (exit code, logs)
# for one that runs to completion. Tests use this to model services and probes.
RunBehaviour = Callable[[ContainerSpec, "FakeDriver"], tuple[int, str] | None]


def _default_behaviour(spec: ContainerSpec, driver: "FakeDriver") -> tuple[int, str] | None:
    return None


DEFAULT_HOST = HostInfo(
    engine_version="27.3.1", arch="x86_64", os="Ubuntu 24.04 LTS", root_dir="/var/lib/docker"
)


@dataclass
class _Container:
    spec: ContainerSpec
    running: bool = False
    exit_code: int | None = None
    logs: str = ""
    networks: dict[str, tuple[str, ...]] = field(default_factory=dict)


class FakeDriver(Driver):
    def __init__(
        self,
        images: Iterable[str] = (),
        unpullable: Iterable[str] = (),
        behaviour: RunBehaviour = _default_behaviour,
        host: HostInfo = DEFAULT_HOST,
        busy_ports: Iterable[int] = (),
    ) -> None:
        self.calls: list[tuple[str, str]] = []
        self.host = host
        self.busy_ports: set[int] = set(busy_ports)
        self.images: set[str] = set(images)
        self.unpullable: set[str] = set(unpullable)
        self.behaviour = behaviour
        self.containers: dict[str, _Container] = {}
        self.volumes: dict[str, dict[str, str]] = {}
        self.networks: dict[str, dict[str, str]] = {}
        self._failures: dict[tuple[str, str], list[str]] = {}

    # Scripting
    def fail_on(self, op: str, name: str, code: str = "DRIVER_OPERATION_FAILED", times: int = 1) -> None:
        """Make the next ``times`` calls of ``op`` on ``name`` fail with ``code``."""
        self._failures.setdefault((op, name), []).extend([code] * times)

    def _call(self, op: str, name: str) -> None:
        self.calls.append((op, name))
        pending = self._failures.get((op, name))
        if pending:
            code = pending.pop(0)
            raise InstallerError(code, f"injected failure: {op} {name}")

    def _get(self, name: str) -> _Container:
        try:
            return self.containers[name]
        except KeyError:
            raise InstallerError("DRIVER_NOT_FOUND", f"container {name}") from None

    def mutating_calls(self) -> list[tuple[str, str]]:
        reads = {
            "image_present",
            "inspect",
            "list_containers",
            "list_volumes",
            "list_networks",
            "logs",
            "host_info",
            "port_free",
        }
        return [c for c in self.calls if c[0] not in reads]

    # Host
    def host_info(self) -> HostInfo:
        self._call("host_info", "")
        return self.host

    def port_free(self, port: int, probe_image: str, labels: dict[str, str]) -> bool:
        self._call("port_free", str(port))
        if probe_image not in self.images:
            self.pull(probe_image)
        published = {h for c in self.containers.values() if c.running for h, _ in c.spec.ports}
        return port not in self.busy_ports and port not in published

    # Images
    def pull(self, image: str) -> None:
        self._call("pull", image)
        if image in self.unpullable:
            raise InstallerError("DRIVER_PULL_FAILED", f"{image}: not found in registry")
        self.images.add(image)

    def image_present(self, image: str) -> bool:
        self._call("image_present", image)
        return image in self.images

    # Containers
    def create_container(self, spec: ContainerSpec) -> None:
        self._call("create_container", spec.name)
        if spec.name in self.containers:
            raise InstallerError("DRIVER_NAME_IN_USE", f"container {spec.name}")
        if spec.image not in self.images:
            raise InstallerError("DRIVER_IMAGE_NOT_FOUND", spec.image)
        if spec.network is not None and spec.network not in self.networks:
            raise InstallerError("DRIVER_NOT_FOUND", f"network {spec.network}")
        for mount in spec.mounts:
            # Docker creates a missing named volume, unlabelled, when a container mounts it.
            self.volumes.setdefault(mount.volume, {})
        container = _Container(spec=spec)
        if spec.network is not None:
            container.networks[spec.network] = (spec.name, *spec.aliases)
        self.containers[spec.name] = container

    def start(self, name: str) -> None:
        self._call("start", name)
        container = self._get(name)
        if container.running:
            return
        taken = self.busy_ports | {
            h for n, c in self.containers.items() if c.running and n != name for h, _ in c.spec.ports
        }
        clash = sorted(h for h, _ in container.spec.ports if h in taken)
        if clash:
            raise InstallerError("DRIVER_PORT_IN_USE", f"container {name}: port {clash[0]}")
        outcome = self.behaviour(container.spec, self)
        if outcome is None:
            container.running, container.exit_code = True, None
        else:
            container.running = False
            container.exit_code, container.logs = outcome

    def stop(self, name: str) -> None:
        self._call("stop", name)
        container = self._get(name)
        if container.running:
            container.running, container.exit_code = False, 0

    def remove(self, name: str) -> None:
        self._call("remove", name)
        self._get(name)
        del self.containers[name]

    def inspect(self, name: str) -> ContainerState | None:
        self._call("inspect", name)
        container = self.containers.get(name)
        return None if container is None else self._state(container)

    def _state(self, container: _Container) -> ContainerState:
        spec = container.spec
        return ContainerState(
            name=spec.name,
            image=spec.image,
            labels=spec.label_dict(),
            running=container.running,
            exit_code=container.exit_code,
            restart=spec.restart,
            env=spec.env_dict(),
            networks=tuple(sorted(container.networks)),
        )

    def list_containers(self, labels: dict[str, str]) -> list[ContainerState]:
        self._call("list_containers", ",".join(f"{k}={v}" for k, v in sorted(labels.items())))
        return [
            self._state(c) for _, c in sorted(self.containers.items()) if matches(c.spec.label_dict(), labels)
        ]

    def logs(self, name: str, tail: int = 200) -> str:
        self._call("logs", name)
        lines = self._get(name).logs.splitlines()
        return "\n".join(lines[-tail:])

    def wait(self, name: str, timeout: float = 60) -> int:
        self._call("wait", name)
        container = self._get(name)
        if container.running or container.exit_code is None:
            raise InstallerError("DRIVER_OPERATION_FAILED", f"timed out waiting for {name} to exit")
        return container.exit_code

    # Volumes
    def create_volume(self, name: str, labels: dict[str, str]) -> None:
        self._call("create_volume", name)
        self.volumes.setdefault(name, dict(labels))

    def list_volumes(self, labels: dict[str, str]) -> list[VolumeState]:
        self._call("list_volumes", ",".join(f"{k}={v}" for k, v in sorted(labels.items())))
        return [VolumeState(n, dict(lbl)) for n, lbl in sorted(self.volumes.items()) if matches(lbl, labels)]

    def remove_volume(self, name: str) -> None:
        self._call("remove_volume", name)
        if name not in self.volumes:
            raise InstallerError("DRIVER_NOT_FOUND", f"volume {name}")
        users = [
            c.spec.name for c in self.containers.values() if any(m.volume == name for m in c.spec.mounts)
        ]
        if users:
            raise InstallerError("DRIVER_OPERATION_FAILED", f"volume {name} is in use by {users}")
        del self.volumes[name]

    # Networks
    def create_network(self, name: str, labels: dict[str, str]) -> None:
        self._call("create_network", name)
        if name in self.networks:
            raise InstallerError("DRIVER_NAME_IN_USE", f"network {name}")
        self.networks[name] = dict(labels)

    def list_networks(self, labels: dict[str, str]) -> list[NetworkState]:
        self._call("list_networks", ",".join(f"{k}={v}" for k, v in sorted(labels.items())))
        return [
            NetworkState(n, dict(lbl)) for n, lbl in sorted(self.networks.items()) if matches(lbl, labels)
        ]

    def remove_network(self, name: str) -> None:
        self._call("remove_network", name)
        if name not in self.networks:
            raise InstallerError("DRIVER_NOT_FOUND", f"network {name}")
        users = [c.spec.name for c in self.containers.values() if name in c.networks]
        if users:
            raise InstallerError("DRIVER_OPERATION_FAILED", f"network {name} is in use by {users}")
        del self.networks[name]

    def connect(self, network: str, container: str, aliases: tuple[str, ...] = ()) -> None:
        self._call("connect", f"{network}:{container}")
        target = self._get(container)
        if network not in self.networks:
            raise InstallerError("DRIVER_NOT_FOUND", f"network {network}")
        target.networks[network] = (container, *aliases)

    def disconnect(self, network: str, container: str) -> None:
        self._call("disconnect", f"{network}:{container}")
        if network not in self.networks:
            raise InstallerError("DRIVER_NOT_FOUND", f"network {network}")
        target = self.containers.get(container)
        if target is not None:
            target.networks.pop(network, None)

    # Helpers for behaviours
    def resolve(self, network: str, alias: str) -> ContainerState | None:
        """Find the running container answering to ``alias`` on ``network``, as Docker's DNS would."""
        for c in self.containers.values():
            if c.running and alias in c.networks.get(network, ()):
                return self._state(c)
        return None

    def replace_spec(self, name: str, **changes: object) -> None:
        """Test helper: alter a stored container's spec, as if someone changed it outside the installer."""
        container = self._get(name)
        container.spec = replace(container.spec, **changes)
