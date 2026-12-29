"""The Docker driver interface (decision 44).

The apply engine talks to Docker only through this interface. There are two implementations: FakeDriver,
which records calls and returns scripted state for unit tests, and DockerDriver, the only code in the
manager that touches the Docker socket. One contract test suite runs against both.
"""

import hashlib
import json
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from typing import BinaryIO

# Every resource the installer creates carries these labels. Listing, cleanup and teardown act on
# labelled resources only, so the installer never touches anything it did not create.
MANAGED_LABEL = "artisanhub.managed"
INSTALL_LABEL = "artisanhub.install_id"
COMPONENT_LABEL = "artisanhub.component"
SPEC_LABEL = "artisanhub.spec_hash"
# A person's OrcaSlicer desktop, its container and its network, by the person's login (V2-ORCA-09). The
# manager starts and stops these as people use them; an apply leaves them to it.
DESKTOP_LABEL = "artisanhub.desktop"

# Decision 6: boot persistence comes from Docker restart policies, never systemd units.
DEFAULT_RESTART = "unless-stopped"


def install_labels(install_id: str) -> dict[str, str]:
    return {MANAGED_LABEL: "true", INSTALL_LABEL: install_id}


@dataclass(frozen=True)
class Mount:
    """A named volume, or with ``bind`` a host folder (``volume`` is then its absolute path), mounted at
    ``target``. Only short-lived helpers bind a host folder, such as the one writing to the backup folder."""

    volume: str
    target: str
    read_only: bool = False
    bind: bool = False
    # A folder inside the volume, mounted instead of the whole volume (Docker Engine 26 and newer). Each
    # person's OrcaSlicer desktop gets only its own folder of the shared outbox this way (V2-ORCA-09). The
    # folder must exist before the container starts.
    subpath: str = ""


@dataclass(frozen=True)
class ContainerSpec:
    name: str
    image: str
    command: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    network: str | None = None
    aliases: tuple[str, ...] = ()
    mounts: tuple[Mount, ...] = ()
    labels: tuple[tuple[str, str], ...] = ()
    restart: str = DEFAULT_RESTART
    # Host ports published to the container, as (host port, container port). Only the proxy publishes
    # anything; databases and services stay on the stack network (V1-DB-01).
    ports: tuple[tuple[int, int], ...] = ()
    # Turn off a health check the image declares. The hub's worker runs from the hub's image, whose check
    # asks a web server the worker does not run, so Docker would report it unhealthy forever.
    no_healthcheck: bool = False
    # The user the container runs as, when not the image's own, such as WP-CLI sharing WordPress's files.
    user: str | None = None
    # The program the container runs, when not the image's own: a shell in rclone's image (round 29).
    entrypoint: tuple[str, ...] | None = None
    # Shared memory in bytes, when not Docker's 64 MB: the OrcaSlicer desktop's browser engine (round 30).
    shm_size: int | None = None
    # More networks the container joins besides ``network``, each with its aliases there: the proxy joins the
    # OrcaSlicer desktop's own network this way (V2-ORCA-06).
    extra_networks: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # A memory limit in bytes, when the container has one: each person's OrcaSlicer desktop (V2-ORCA-09).
    memory: int | None = None
    # Linux capabilities taken away and given, and network settings of the container's own namespace: the
    # OrcaSlicer desktops' router, which forwards and has NET_ADMIN and nothing else (V2-ORCA-13).
    cap_drop: tuple[str, ...] = ()
    cap_add: tuple[str, ...] = ()
    sysctls: tuple[tuple[str, str], ...] = ()
    # The host's graphics card, by kind ("nvidia"), when the container uses it: the OrcaSlicer desktops with
    # AHI_DESKTOP_GPU set (V2-ORCA-16, manager.gpu).
    gpus: str | None = None
    # Full rights over the machine, with its process list: only the one-shot helper that asks the machine
    # about its updates and restarts it (manager.machine), never a service.
    host_root: bool = False

    def spec_hash(self) -> str:
        """A hash of everything that defines the container, so a changed spec means a replaced container."""
        body = asdict(self)
        body["labels"] = [pair for pair in self.labels if pair[0] != SPEC_LABEL]
        # Mount options left at their defaults are left out, so existing containers keep their hash.
        body["mounts"] = [
            {k: v for k, v in asdict(m).items() if k in ("volume", "target") or v} for m in self.mounts
        ]
        if not self.ports:
            # Containers that publish nothing keep the hash they had before ports existed.
            del body["ports"]
        if not self.no_healthcheck:
            # Containers that keep their image's check keep the hash they had before this existed.
            del body["no_healthcheck"]
        if self.user is None:
            # Containers that run as their image's user keep the hash they had before this existed.
            del body["user"]
        if self.entrypoint is None:
            del body["entrypoint"]
        if self.shm_size is None:
            # Containers with Docker's default keep the hash they had before this existed.
            del body["shm_size"]
        if not self.extra_networks:
            # Containers on one network keep the hash they had before this existed.
            del body["extra_networks"]
        if self.memory is None:
            # Containers with no memory limit keep the hash they had before this existed.
            del body["memory"]
        for name in ("cap_drop", "cap_add", "sysctls"):
            if not getattr(self, name):
                # Containers with Docker's defaults keep the hash they had before these existed.
                del body[name]
        if self.gpus is None:
            # Containers without the graphics card keep the hash they had before this existed.
            del body["gpus"]
        if not self.host_root:
            # Containers without rights over the machine keep the hash they had before this existed.
            del body["host_root"]
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]

    def with_spec_label(self) -> "ContainerSpec":
        labels = dict(self.labels)
        labels.pop(SPEC_LABEL, None)
        labels[SPEC_LABEL] = self.spec_hash()
        return replace(self, labels=tuple(sorted(labels.items())))

    def label_dict(self) -> dict[str, str]:
        return dict(self.labels)

    def env_dict(self) -> dict[str, str]:
        return dict(self.env)


@dataclass(frozen=True)
class ContainerState:
    name: str
    image: str
    labels: dict[str, str]
    running: bool
    exit_code: int | None
    restart: str
    env: dict[str, str] = field(default_factory=dict)
    networks: tuple[str, ...] = ()
    # Docker's health status: starting, healthy or unhealthy, or empty when the container has no check.
    health: str = ""
    # Docker's full id of the container, which names its cgroup on the host (manager.parking).
    id: str = ""


@dataclass(frozen=True)
class ImageInfo:
    """An image on this machine: Docker's id for it, and the environment and labels it was built with."""

    id: str
    env: dict[str, str] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class HostInfo:
    """What the Docker host reports about itself, for preflight (V1-PRE-01)."""

    engine_version: str
    arch: str  # Docker's spelling, such as x86_64 or aarch64
    os: str
    root_dir: str
    memory_bytes: int = 0  # what the host reports as its total memory; 0 when it does not say
    engine_id: str = (
        ""  # Docker's own identifier for this engine, part of the installation's fingerprint (B16)
    )
    name: str = ""  # the machine's name, which a container cannot see for itself


@dataclass(frozen=True)
class VolumeState:
    name: str
    labels: dict[str, str]


@dataclass(frozen=True)
class NetworkState:
    name: str
    labels: dict[str, str]
    # True for a network with no route out of the machine (Docker's "internal").
    internal: bool = False
    # The network's IPv4 subnet, as Docker gave it out, in CIDR form; empty when Docker did not say.
    subnet: str = ""


def matches(labels: dict[str, str], wanted: dict[str, str]) -> bool:
    return all(labels.get(k) == v for k, v in wanted.items())


# Called during a pull with (bytes downloaded, bytes known): see Driver.pull.
PullProgress = Callable[[int, int], None]


class Driver(ABC):
    # Host
    @abstractmethod
    def host_info(self) -> HostInfo: ...

    @abstractmethod
    def port_free(self, port: int, probe_image: str, labels: dict[str, str]) -> bool:
        """Whether a host port can be published, found by briefly publishing it from a probe container.

        This sees ports held by anything on the host, not only by containers.
        """

    # Images
    @abstractmethod
    def pull(self, image: str, progress: PullProgress | None = None) -> None:
        """Pull an image. ``progress``, if given, is called with the bytes downloaded so far and the bytes
        known so far, which grows as Docker learns of more layers (B10)."""

    @abstractmethod
    def image_present(self, image: str) -> bool: ...

    @abstractmethod
    def image_info(self, image: str) -> ImageInfo | None:
        """An image on this machine, or None when it is not here."""

    @abstractmethod
    def remove_image(self, image: str) -> None:
        """Remove an image from this machine. One that is not here is not an error; one a container uses is
        refused by Docker and stays."""

    # Containers
    @abstractmethod
    def create_container(self, spec: ContainerSpec) -> None: ...

    @abstractmethod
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
        """Create a container like ``source``, which someone else may have made with options of their own,
        from ``image``: the same mounts, ports, networks, limits and settings (V2-TRAIN-05). What came from
        the old image, its environment and labels, comes from the new one instead. ``aliases`` are added to
        its names on the networks it is on. With ``helper`` it gets the mounts and environment alone: no
        ports, no network and no health check, to run ``command`` beside the source. Not started."""

    @abstractmethod
    def rename(self, name: str, new: str) -> None:
        """Give a container, running or not, another name."""

    @abstractmethod
    def set_restart(self, name: str, policy: str) -> None:
        """Change a container's restart policy ("no", "unless-stopped" and so on)."""

    @abstractmethod
    def start(self, name: str) -> None: ...

    @abstractmethod
    def stop(self, name: str) -> None: ...

    @abstractmethod
    def remove(self, name: str) -> None:
        """Remove a container, stopping it first if it is running."""

    @abstractmethod
    def inspect(self, name: str) -> ContainerState | None: ...

    @abstractmethod
    def list_containers(self, labels: dict[str, str]) -> list[ContainerState]: ...

    @abstractmethod
    def logs(self, name: str, tail: int = 200) -> str: ...

    @abstractmethod
    def wait(self, name: str, timeout: float = 60) -> int:
        """Wait for a container to exit and return its exit code."""

    @abstractmethod
    def exec(
        self, name: str, command: tuple[str, ...], privileged: bool = False, user: str | None = None
    ) -> tuple[int, str]:
        """Run a command in a running container, as its own user, and return its exit code and output.
        Used to read what a container itself knows, such as whether its port has connections, and, with
        ``privileged`` as root, for the one thing the manager does inside an OrcaSlicer desktop: its rules
        and its route to the router (V2-ORCA-13). The privileges are that command's alone, never the
        container's."""

    @abstractmethod
    def address(self, name: str, network: str) -> str:
        """The container's IPv4 address on a network, or empty when it is not on it."""

    @abstractmethod
    def copy_from(self, name: str, path: str, dest: BinaryIO) -> None:
        """Write a tar stream of ``path`` in a container, running or not, to ``dest``. A folder comes out
        under its own name, as ``docker cp`` does, with owners and modes kept."""

    @abstractmethod
    def copy_to(self, name: str, path: str, source: BinaryIO) -> None:
        """Unpack the tar stream ``source`` into the existing folder ``path`` of a container, running or
        not, keeping the owners and modes it carries."""

    # Volumes
    @abstractmethod
    def create_volume(self, name: str, labels: dict[str, str]) -> None:
        """Create a volume. Creating one that already exists is not an error, as in Docker."""

    @abstractmethod
    def list_volumes(self, labels: dict[str, str]) -> list[VolumeState]: ...

    @abstractmethod
    def remove_volume(self, name: str) -> None: ...

    # Networks
    @abstractmethod
    def create_network(
        self, name: str, labels: dict[str, str], internal: bool = False, subnet: str | None = None
    ) -> None:
        """A bridge network. ``internal`` gives it no route out of the machine (V2-ORCA-06). ``subnet``, in
        CIDR form, is the one it gets instead of the next one Docker would give out: each person's OrcaSlicer
        desktop's network comes from a range the proxy refuses as a whole (V2-ORCA-09)."""

    @abstractmethod
    def list_networks(self, labels: dict[str, str]) -> list[NetworkState]:
        """The networks carrying these labels; with none, every network on the host."""

    @abstractmethod
    def remove_network(self, name: str) -> None: ...

    @abstractmethod
    def connect(self, network: str, container: str, aliases: tuple[str, ...] = ()) -> None: ...

    @abstractmethod
    def disconnect(self, network: str, container: str) -> None:
        """Detach a container from a network. Detaching one that is not attached is not an error."""
