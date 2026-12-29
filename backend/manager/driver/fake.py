"""An in-memory Driver for unit tests.

It records every call in order, returns scripted state, and can be told to fail a named call with a named
error, so failed and interrupted applies can be tested. It follows Docker's own rules where the contract
tests check them: an image must be present before create, names are unique, a volume or network in use
cannot be removed, and creating an existing volume is not an error.
"""

import hashlib
import io
import posixpath
import tarfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import BinaryIO

from manager.driver.base import (
    DEFAULT_RESTART,
    ContainerSpec,
    ContainerState,
    Driver,
    HostInfo,
    ImageInfo,
    NetworkState,
    PullProgress,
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
    engine_version="27.3.1",
    arch="x86_64",
    os="Ubuntu 24.04 LTS",
    root_dir="/var/lib/docker",
    memory_bytes=8 * 1000**3,
    name="workshop-server",
)


@dataclass
class _Container:
    spec: ContainerSpec
    running: bool = False
    exit_code: int | None = None
    logs: str = ""
    networks: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # Docker's id, which a container keeps when it is renamed.
    id: str = ""
    # Docker's health status, for a test to set.
    health: str = ""
    # Files in the container's own filesystem, by absolute path.
    files: dict[str, "FakeFile"] = field(default_factory=dict)


@dataclass
class FakeFile:
    data: bytes
    mode: int = 0o644
    uid: int = 0
    gid: int = 0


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
        # What image_info answers for an image, when a test says, and how many containers each name has had.
        self.image_infos: dict[str, ImageInfo] = {}
        self._made: dict[str, int] = {}
        self.volumes: dict[str, dict[str, str]] = {}
        self.networks: dict[str, dict[str, str]] = {}
        # Each network's (internal, subnet), the subnet given out the way Docker would, one per network.
        self.network_options: dict[str, tuple[bool, str]] = {}
        self._subnets = 0
        # What exec answers, by container name: (command) to (exit code, output). Unscripted: (0, "").
        self.exec_answers: dict[str, Callable[[tuple[str, ...]], tuple[int, str]]] = {}
        # Every exec, as (container, command, privileged, user).
        self.execs: list[tuple[str, tuple[str, ...], bool, str | None]] = []
        # What is stored in each volume, and in each host folder a container has bound: path inside it to
        # file. Host folders exist when a test creates them, or when bound to a container.
        self.volume_files: dict[str, dict[str, FakeFile]] = {}
        self.host_files: dict[str, dict[str, FakeFile]] = {}
        # Host folders a container may not write to, as for a folder the user cannot write.
        self.read_only_hosts: set[str] = set()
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
            "image_info",
            "inspect",
            "list_containers",
            "list_volumes",
            "list_networks",
            "logs",
            "host_info",
            "port_free",
            "copy_from",
            "exec",
            "address",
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
    def pull(self, image: str, progress: PullProgress | None = None) -> None:
        self._call("pull", image)
        if image in self.unpullable:
            raise InstallerError("DRIVER_PULL_FAILED", f"{image}: not found in registry")
        if progress is not None:
            for done in (0, 40_000_000, 100_000_000):
                progress(done, 100_000_000)
        self.images.add(image)

    def image_present(self, image: str) -> bool:
        self._call("image_present", image)
        return image in self.images

    def image_info(self, image: str) -> ImageInfo | None:
        self._call("image_info", image)
        if image not in self.images:
            return None
        return self.image_infos.get(image) or ImageInfo(
            id=f"sha256:{hashlib.sha256(image.encode()).hexdigest()}"
        )

    # Containers
    def remove_image(self, image: str) -> None:
        self._call("remove_image", image)
        if any(c.spec.image == image for c in self.containers.values()):
            raise InstallerError("DRIVER_OPERATION_FAILED", f"{image} is in use")
        self.images.discard(image)

    def _new_id(self, name: str) -> str:
        """The hash of the name for the first container of a name, and another for each one after it."""
        self._made[name] = self._made.get(name, 0) + 1
        count = self._made[name]
        return hashlib.sha256((name if count == 1 else f"{name}#{count}").encode()).hexdigest()

    def clone(
        self,
        source: str,
        name: str,
        image: str,
        *,
        command: tuple[str, ...] = (),
        aliases: tuple[str, ...] = (),
        labels: tuple[tuple[str, str], ...] = (),
        restart: str = DEFAULT_RESTART,
        helper: bool = False,
    ) -> None:
        self._call("clone", name)
        old = self._get(source)
        if name in self.containers:
            raise InstallerError("DRIVER_NAME_IN_USE", f"container {name}")
        if image not in self.images and not any(
            i.id == image for i in map(self.image_info, set(self.images))
        ):
            raise InstallerError("DRIVER_IMAGE_NOT_FOUND", image)
        spec = replace(
            old.spec,
            name=name,
            image=image,
            command=command or old.spec.command,
            aliases=() if helper else tuple(dict.fromkeys((*old.spec.aliases, *aliases))),
            labels=tuple(sorted({**old.spec.label_dict(), **dict(labels)}.items())),
            restart=restart,
            ports=() if helper else old.spec.ports,
            network=None if helper else old.spec.network,
        )
        made = _Container(spec=spec, id=self._new_id(name))
        if not helper:
            made.networks = {
                n: (name, *(a for a in names if a != old.spec.name), *aliases)
                for n, names in old.networks.items()
            }
        self.containers[name] = made

    def rename(self, name: str, new: str) -> None:
        self._call("rename", name)
        container = self._get(name)
        if new in self.containers:
            raise InstallerError("DRIVER_NAME_IN_USE", f"container {new}")
        container.spec = replace(container.spec, name=new)
        self.containers[new] = self.containers.pop(name)

    def set_restart(self, name: str, policy: str) -> None:
        self._call("set_restart", name)
        container = self._get(name)
        container.spec = replace(container.spec, restart=policy)

    def create_container(self, spec: ContainerSpec) -> None:
        self._call("create_container", spec.name)
        if spec.name in self.containers:
            raise InstallerError("DRIVER_NAME_IN_USE", f"container {spec.name}")
        if spec.image not in self.images:
            raise InstallerError("DRIVER_IMAGE_NOT_FOUND", spec.image)
        if spec.network is not None and spec.network not in self.networks:
            raise InstallerError("DRIVER_NOT_FOUND", f"network {spec.network}")
        for network, _ in spec.extra_networks:
            if network not in self.networks:
                raise InstallerError("DRIVER_NOT_FOUND", f"network {network}")
        for mount in spec.mounts:
            if mount.subpath and (mount.bind or mount.volume not in self.volumes):
                # Docker mounts a folder of an existing volume only.
                raise InstallerError("DRIVER_OPERATION_FAILED", f"no volume {mount.volume} for a subpath")
            if mount.bind:
                # Docker creates a missing host folder too, owned by root.
                self.host_files.setdefault(mount.volume, {})
                continue
            # Docker creates a missing named volume, unlabelled, when a container mounts it.
            self.volumes.setdefault(mount.volume, {})
        container = _Container(spec=spec, id=self._new_id(spec.name))
        if spec.network is not None:
            container.networks[spec.network] = (spec.name, *spec.aliases)
        for network, aliases in spec.extra_networks:
            container.networks[network] = (spec.name, *aliases)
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
            health=container.health,
            id=container.id,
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

    def exec(
        self, name: str, command: tuple[str, ...], privileged: bool = False, user: str | None = None
    ) -> tuple[int, str]:
        self._call("exec", name)
        self.execs.append((name, tuple(command), privileged, user))
        container = self._get(name)
        if not container.running:
            raise InstallerError("DRIVER_OPERATION_FAILED", f"container {name} is not running")
        answer = self.exec_answers.get(name)
        return answer(tuple(command)) if answer else (0, "")

    def address(self, name: str, network: str) -> str:
        self._call("address", f"{name}:{network}")
        container = self.containers.get(name)
        if container is None or network not in container.networks:
            return ""
        _, subnet = self.network_options.get(network, (False, ""))
        base, _, _ = subnet.partition("/")
        if not base:
            return ""
        head, _, last = base.rpartition(".")
        names = sorted(c for c, x in self.containers.items() if network in x.networks)
        return f"{head}.{int(last) + 2 + names.index(name)}"

    # Files
    def _locate(self, container: _Container, path: str) -> tuple[dict[str, FakeFile] | None, str, bool]:
        """Where ``path`` lives: the mount holding it (its file table, the path inside it, read-only) or the
        container's own files (None, the absolute path, False)."""
        path = posixpath.normpath(path)
        best = None
        for mount in container.spec.mounts:
            target = posixpath.normpath(mount.target)
            if path == target or path.startswith(target + "/"):
                if best is None or len(target) > len(posixpath.normpath(best.target)):
                    best = mount
        if best is None:
            return None, path, False
        inner = posixpath.relpath(path, posixpath.normpath(best.target))
        inner = "" if inner == "." else inner
        if best.bind:
            table = self.host_files.setdefault(best.volume, {})
            read_only = best.read_only or best.volume in self.read_only_hosts
        else:
            table = self.volume_files.setdefault(best.volume, {})
            read_only = best.read_only
        return table, inner, read_only

    def _entries(self, container: _Container, path: str) -> list[tuple[str, FakeFile]]:
        """Every file under ``path`` (or the file itself), as (absolute path, file)."""
        path = posixpath.normpath(path)
        found: dict[str, FakeFile] = {}
        for local, item in container.files.items():
            if local == path or local.startswith(path.rstrip("/") + "/"):
                found[local] = item
        for mount in container.spec.mounts:
            table = (self.host_files if mount.bind else self.volume_files).get(mount.volume, {})
            base = posixpath.normpath(mount.target)
            for inner, item in table.items():
                full = posixpath.join(base, inner)
                if full == path or full.startswith(path.rstrip("/") + "/"):
                    found[full] = item
        return sorted(found.items())

    def write_file(
        self, name: str, path: str, data: bytes, mode: int = 0o644, uid: int = 0, gid: int = 0
    ) -> None:
        """Helper for behaviours: write a file into a container, landing in a volume if one is mounted."""
        container = self._get(name)
        table, inner, read_only = self._locate(container, path)
        if read_only:
            raise InstallerError("DRIVER_OPERATION_FAILED", f"read-only file system: {path}")
        item = FakeFile(data, mode, uid, gid)
        if table is None:
            container.files[posixpath.normpath(path)] = item
        else:
            table[inner] = item

    def read_files(self, name: str, path: str) -> dict[str, bytes]:
        """Helper for behaviours: the files under ``path`` in a container, by absolute path."""
        return {p: f.data for p, f in self._entries(self._get(name), path)}

    def remove_file(self, name: str, path: str) -> None:
        container = self._get(name)
        table, inner, read_only = self._locate(container, path)
        if read_only:
            raise InstallerError("DRIVER_OPERATION_FAILED", f"read-only file system: {path}")
        if table is None:
            container.files.pop(posixpath.normpath(path), None)
        else:
            table.pop(inner, None)

    def copy_from(self, name: str, path: str, dest: BinaryIO) -> None:
        self._call("copy_from", f"{name}:{path}")
        container = self._get(name)
        entries = self._entries(container, path)
        path = posixpath.normpath(path)
        is_mount = any(posixpath.normpath(m.target) == path for m in container.spec.mounts)
        if not entries and not is_mount:
            raise InstallerError("DRIVER_NOT_FOUND", f"{name}:{path}")
        parent = posixpath.dirname(path)
        with tarfile.open(fileobj=dest, mode="w|") as tar:
            if is_mount:
                folder = tarfile.TarInfo(posixpath.basename(path))
                folder.type, folder.mode = tarfile.DIRTYPE, 0o755
                tar.addfile(folder)
            for full, item in entries:
                info = tarfile.TarInfo(posixpath.relpath(full, parent))
                info.size, info.mode, info.uid, info.gid = len(item.data), item.mode, item.uid, item.gid
                tar.addfile(info, io.BytesIO(item.data))

    def copy_to(self, name: str, path: str, source: BinaryIO) -> None:
        self._call("copy_to", f"{name}:{path}")
        container = self._get(name)
        with tarfile.open(fileobj=source, mode="r|") as tar:
            for info in tar:
                if info.isdir():
                    continue
                if not info.isfile():
                    raise InstallerError("DRIVER_OPERATION_FAILED", f"unsupported entry {info.name}")
                handle = tar.extractfile(info)
                data = handle.read() if handle else b""
                full = posixpath.normpath(posixpath.join(path, info.name))
                table, inner, read_only = self._locate(container, full)
                if read_only:
                    raise InstallerError("DRIVER_OPERATION_FAILED", f"read-only file system: {full}")
                item = FakeFile(data, info.mode, info.uid, info.gid)
                if table is None:
                    container.files[full] = item
                else:
                    table[inner] = item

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
        self.volume_files.pop(name, None)

    # Networks
    def create_network(
        self, name: str, labels: dict[str, str], internal: bool = False, subnet: str | None = None
    ) -> None:
        self._call("create_network", name)
        if name in self.networks:
            raise InstallerError("DRIVER_NAME_IN_USE", f"network {name}")
        if subnet is not None and any(s == subnet for _, s in self.network_options.values()):
            raise InstallerError("DRIVER_OPERATION_FAILED", f"subnet {subnet} overlaps another network")
        self.networks[name] = dict(labels)
        self._subnets += 1
        # Slices of a documentation range, so no test names a real private address.
        given = subnet or f"198.51.100.{(self._subnets * 16) % 256}/28"
        self.network_options[name] = (internal, given)

    def list_networks(self, labels: dict[str, str]) -> list[NetworkState]:
        self._call("list_networks", ",".join(f"{k}={v}" for k, v in sorted(labels.items())))
        return [
            NetworkState(n, dict(lbl), *self.network_options.get(n, (False, "")))
            for n, lbl in sorted(self.networks.items())
            if matches(lbl, labels)
        ]

    def remove_network(self, name: str) -> None:
        self._call("remove_network", name)
        if name not in self.networks:
            raise InstallerError("DRIVER_NOT_FOUND", f"network {name}")
        users = [c.spec.name for c in self.containers.values() if name in c.networks]
        if users:
            raise InstallerError("DRIVER_OPERATION_FAILED", f"network {name} is in use by {users}")
        del self.networks[name]
        self.network_options.pop(name, None)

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
