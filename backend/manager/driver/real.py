"""The real Driver, over the Docker Engine API.

This is the only module in the manager that imports the Docker client or opens the socket (V0-DRV-04).
Keeping socket handling here makes it one auditable place. Docker's errors are translated into catalogue
codes so the rest of the installer never sees a Docker exception.
"""

import contextlib
import logging
import time
import uuid
from typing import BinaryIO

import docker
from docker import errors as docker_errors
from docker.types import DeviceRequest, IPAMConfig, IPAMPool, LogConfig
from docker.types import Mount as DockerMount
from requests import exceptions as requests_errors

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
)
from manager.errors import InstallerError

log = logging.getLogger("manager.driver")

# How long to wait before each further try of a download.
PULL_RETRY_SECONDS = (5, 10, 20)


def _label_filter(labels: dict[str, str]) -> dict[str, list[str]]:
    return {"label": [f"{k}={v}" for k, v in sorted(labels.items())]}


def _explain(exc: Exception) -> str:
    return getattr(exc, "explanation", None) or str(exc)


def _split_image(image: str) -> tuple[str, str]:
    """Split a reference into what the pull call takes. A digest wins over a tag: images the installer
    runs are pinned as name:tag@sha256:..., where the tag is only there for people reading it."""
    if "@" in image:
        name, digest = image.split("@", 1)
        last = name.rsplit("/", 1)[-1]
        if ":" in last:
            name = name.rsplit(":", 1)[0]
        return name, digest
    name, _, tag = image.rpartition(":")
    if not name or "/" in tag:
        return image, "latest"
    return name, tag


# Each container keeps at most 3 log files of 10 MB (round 29).
LOG_LIMITS = {"max-size": "10m", "max-file": "3"}


def _ipv4_subnet(network: dict) -> str:
    """The first IPv4 subnet Docker gave a network, from its IPAM settings."""
    for config in (network.get("IPAM") or {}).get("Config") or []:
        subnet = str((config or {}).get("Subnet") or "")
        if subnet and ":" not in subnet:
            return subnet
    return ""


def _env_dict(items: list[str] | None) -> dict[str, str]:
    return {key: value for key, _, value in (item.partition("=") for item in items or [])}


def _like(
    raw: dict,
    base: dict,
    image: str,
    command: tuple[str, ...],
    aliases: tuple[str, ...],
    labels: dict[str, str],
    restart: str,
    helper: bool,
) -> tuple[dict, list[tuple[str, list[str]]]]:
    """The create request for a container like the inspected one (Driver.clone), and the networks to join
    besides its first, each with its names there. ``base`` is the configuration of the image it runs, whose
    own settings are left for the new image to give."""
    config, host = raw.get("Config") or {}, dict(raw.get("HostConfig") or {})
    built = set(base.get("Env") or [])
    old_labels = base.get("Labels") or {}
    body: dict = {
        "Image": image,
        "Env": [item for item in config.get("Env") or [] if item not in built],
        "Labels": {k: v for k, v in (config.get("Labels") or {}).items() if old_labels.get(k) != v} | labels,
    }
    for key in ("Cmd", "Entrypoint", "User", "WorkingDir"):
        if config.get(key) and config.get(key) != base.get(key):
            body[key] = config[key]
    if command:
        body["Cmd"] = list(command)
    host["RestartPolicy"] = {"Name": restart, "MaximumRetryCount": 0}
    if helper:
        keep = ("Binds", "Mounts", "LogConfig", "SecurityOpt", "GroupAdd", "UsernsMode", "RestartPolicy")
        body["HostConfig"] = {k: v for k, v in host.items() if k in keep} | {"NetworkMode": "none"}
        body["Healthcheck"] = {"Test": ["NONE"]}
        return body, []
    body["HostConfig"] = host
    body["ExposedPorts"] = {port: {} for port in host.get("PortBindings") or {}}
    own = {str(raw.get("Id") or "")[:12], str(config.get("Hostname") or "")}
    networks = {
        name: sorted({a for a in (found or {}).get("Aliases") or [] if a not in own} | set(aliases))
        for name, found in ((raw.get("NetworkSettings") or {}).get("Networks") or {}).items()
    }
    first = str(host.get("NetworkMode") or "")
    if first in networks and first != "bridge":
        body["NetworkingConfig"] = {"EndpointsConfig": {first: {"Aliases": networks[first]}}}
    others = [(n, a) for n, a in networks.items() if n not in (first, "bridge", "host", "none")]
    return body, others


def _gpu_host_config(kind: str | None) -> dict:
    """Docker's settings for the host's graphics card (V2-ORCA-16): NVIDIA's runtime, every card with the
    capabilities a web desktop uses, and the modeset device Vulkan needs."""
    if kind != "nvidia":
        return {}
    return {
        "runtime": "nvidia",
        "device_requests": [
            DeviceRequest(
                driver="nvidia", count=-1, capabilities=[["gpu", "compute", "video", "graphics", "utility"]]
            )
        ],
        "devices": ["/dev/nvidia-modeset:/dev/nvidia-modeset:rwm"],
    }


# Seconds a container gets after SIGTERM before Docker kills it, when the manager stops or replaces it. The
# engine needs about 17 s with camera viewers open: 5 s for its open requests, up to 5 s for each camera probe
# to close its printer session, then the rest of its shutdown. At 10 s it was still killed mid-shutdown.
STOP_TIMEOUT_S = 30


# How long Docker may take over one answer. While a busy disk catches up, making or removing a container has
# taken more than two minutes, and giving up then failed a backup that was going well.
ANSWER_TIMEOUT_S = 600


class DockerDriver(Driver):
    def __init__(
        self, base_url: str | None = None, timeout: int = ANSWER_TIMEOUT_S, any_host_port: bool = False
    ) -> None:
        # With any_host_port, Docker picks a free host port for each published port, so test installs can run
        # side by side on one machine. Installs never set it: there the host port is the point.
        self._any_host_port = any_host_port
        try:
            if base_url:
                self._client = docker.DockerClient(base_url=base_url, timeout=timeout)
            else:
                self._client = docker.from_env(timeout=timeout)
            self._client.ping()
        except (docker_errors.DockerException, requests_errors.RequestException) as exc:
            raise InstallerError("DRIVER_DOCKER_UNAVAILABLE", _explain(exc)) from exc
        self._api = self._client.api

    def _fail(self, exc: Exception, subject: str, conflict: str = "DRIVER_NAME_IN_USE") -> InstallerError:
        """Translate a Docker error. ``conflict`` is what a 409 means for this operation: a name already
        taken when creating, a resource still in use when removing."""
        if isinstance(exc, docker_errors.ImageNotFound):
            return InstallerError("DRIVER_IMAGE_NOT_FOUND", subject)
        if isinstance(exc, docker_errors.NotFound):
            return InstallerError("DRIVER_NOT_FOUND", f"{subject}: {_explain(exc)}")
        if isinstance(exc, docker_errors.APIError) and exc.status_code == 409:
            return InstallerError(conflict, f"{subject}: {_explain(exc)}")
        return InstallerError("DRIVER_OPERATION_FAILED", f"{subject}: {_explain(exc)}")

    # Host
    def host_info(self) -> HostInfo:
        try:
            version = self._api.version()
            info = self._api.info()
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, "docker info") from exc
        return HostInfo(
            engine_version=str(version.get("Version", "")),
            arch=str(info.get("Architecture", "")),
            os=str(info.get("OperatingSystem", "")),
            root_dir=str(info.get("DockerRootDir", "")),
            memory_bytes=int(info.get("MemTotal") or 0),
            engine_id=str(info.get("ID") or ""),
            name=str(info.get("Name") or ""),
        )

    def port_free(self, port: int, probe_image: str, labels: dict[str, str]) -> bool:
        name = f"ahi-portprobe-{port}-{uuid.uuid4().hex[:8]}"
        if not self.image_present(probe_image):
            self.pull(probe_image)
        self.create_container(
            ContainerSpec(
                name=name,
                image=probe_image,
                command=("true",),
                labels=tuple(labels.items()),
                restart="no",
                ports=((port, port),),
            )
        )
        try:
            self._api.start(name)
            return True
        except docker_errors.APIError as exc:
            text = _explain(exc).lower()
            if "already allocated" in text or "address already in use" in text:
                return False
            raise self._fail(exc, f"port probe {port}") from exc
        finally:
            self.remove(name)

    # Images
    def pull(self, image: str, progress: PullProgress | None = None) -> None:
        # A registry can fail for a moment, even with "not found" for a layer it has (ghcr.io, Dec 31, 2026).
        # Docker keeps the layers it already has, so another try only fetches the rest.
        for wait in PULL_RETRY_SECONDS:
            try:
                return self._pull(image, progress)
            except InstallerError as exc:
                log.warning("pulling %s failed, trying again in %s s: %s", image, wait, exc.detail)
                time.sleep(wait)
        self._pull(image, progress)

    def _pull(self, image: str, progress: PullProgress | None = None) -> None:
        repo, tag = _split_image(image)
        try:
            if progress is None:
                self._api.pull(repo, tag=tag)
                return
            # Streamed, Docker reports each layer as it downloads; a failure arrives as an event, not an
            # exception (B10).
            layers: dict[str, tuple[int, int]] = {}
            for event in self._api.pull(repo, tag=tag, stream=True, decode=True):
                if "error" in event:
                    raise InstallerError("DRIVER_PULL_FAILED", f"{image}: {event['error']}")
                layer, status = event.get("id"), event.get("status", "")
                detail = event.get("progressDetail") or {}
                if not layer:
                    continue
                if status == "Downloading" and detail.get("total"):
                    layers[layer] = (int(detail.get("current", 0)), int(detail["total"]))
                elif status in ("Download complete", "Pull complete") and layer in layers:
                    layers[layer] = (layers[layer][1], layers[layer][1])
                else:
                    continue
                progress(sum(c for c, _ in layers.values()), sum(t for _, t in layers.values()))
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise InstallerError("DRIVER_PULL_FAILED", f"{image}: {_explain(exc)}") from exc

    def image_present(self, image: str) -> bool:
        try:
            self._api.inspect_image(image)
            return True
        except docker_errors.NotFound:
            return False
        except docker_errors.APIError as exc:
            raise self._fail(exc, image) from exc

    def image_info(self, image: str) -> ImageInfo | None:
        try:
            raw = self._api.inspect_image(image)
        except docker_errors.NotFound:
            return None
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, image) from exc
        config = raw.get("Config") or {}
        return ImageInfo(
            id=str(raw.get("Id") or ""),
            env=_env_dict(config.get("Env")),
            labels=dict(config.get("Labels") or {}),
        )

    def remove_image(self, image: str) -> None:
        try:
            self._api.remove_image(image)
        except docker_errors.NotFound:
            pass
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, image) from exc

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
        try:
            raw = self._api.inspect_container(source)
            try:
                base = self._api.inspect_image(raw["Image"]).get("Config") or {}
            except docker_errors.NotFound:
                base = {}  # the old image is gone: everything is taken as the container's own
            body, others = _like(raw, base, image, command, aliases, dict(labels), restart, helper)
            self._api.create_container_from_config(body, name)
            for network, names in others:
                self._api.connect_container_to_network(name, network, aliases=names or None)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            if isinstance(exc, docker_errors.NotFound) and "image" in _explain(exc).lower():
                raise InstallerError("DRIVER_IMAGE_NOT_FOUND", image) from exc
            raise self._fail(exc, f"container {name}") from exc

    def rename(self, name: str, new: str) -> None:
        try:
            self._api.rename(name, new)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"container {name}") from exc

    def set_restart(self, name: str, policy: str) -> None:
        try:
            self._api.update_container(name, restart_policy={"Name": policy})
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"container {name}") from exc

    # Containers
    def create_container(self, spec: ContainerSpec) -> None:
        api = self._api
        try:
            binds = [m for m in spec.mounts if not m.subpath]
            mounts = []
            for m in spec.mounts:
                if m.subpath:
                    # A folder of a volume: only Docker's mount form says so (Engine 26 and newer).
                    found = DockerMount(m.target, m.volume, type="volume", read_only=m.read_only)
                    found["VolumeOptions"] = {"Subpath": m.subpath}
                    mounts.append(found)
            host_config = api.create_host_config(
                restart_policy={"Name": spec.restart},
                binds={m.volume: {"bind": m.target, "mode": "ro" if m.read_only else "rw"} for m in binds},
                mounts=mounts or None,
                mem_limit=spec.memory,
                network_mode=spec.network,
                port_bindings={f"{c}/tcp": None if self._any_host_port else h for h, c in spec.ports} or None,
                # Logs are capped per container (round 29), so a chatty service cannot fill a small disk.
                log_config=LogConfig(type=LogConfig.types.JSON, config=LOG_LIMITS),
                shm_size=spec.shm_size,
                cap_drop=list(spec.cap_drop) or None,
                cap_add=list(spec.cap_add) or None,
                sysctls=dict(spec.sysctls) or None,
                privileged=spec.host_root,
                pid_mode="host" if spec.host_root else None,
                **_gpu_host_config(spec.gpus),
            )
            networking_config = None
            if spec.network is not None:
                networking_config = api.create_networking_config(
                    {spec.network: api.create_endpoint_config(aliases=list(spec.aliases))}
                )
            api.create_container(
                image=spec.image,
                name=spec.name,
                command=list(spec.command) or None,
                environment=spec.env_dict(),
                labels=spec.label_dict(),
                volumes=[m.target for m in binds] or None,
                ports=[c for _, c in spec.ports] or None,
                host_config=host_config,
                networking_config=networking_config,
                healthcheck={"test": ["NONE"]} if spec.no_healthcheck else None,
                user=spec.user,
                entrypoint=list(spec.entrypoint) if spec.entrypoint is not None else None,
                detach=True,
            )
            # Docker creates a container on one network; the others are joined before it starts.
            for network, aliases in spec.extra_networks:
                api.connect_container_to_network(spec.name, network, aliases=list(aliases) or None)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            if isinstance(exc, docker_errors.NotFound) and "image" in _explain(exc).lower():
                raise InstallerError("DRIVER_IMAGE_NOT_FOUND", spec.image) from exc
            raise self._fail(exc, f"container {spec.name}") from exc

    def start(self, name: str) -> None:
        try:
            self._api.start(name)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            text = _explain(exc).lower()
            if "already allocated" in text or "address already in use" in text:
                raise InstallerError("DRIVER_PORT_IN_USE", f"container {name}: {_explain(exc)}") from exc
            raise self._fail(exc, f"container {name}") from exc

    def stop(self, name: str) -> None:
        try:
            self._api.stop(name, timeout=STOP_TIMEOUT_S)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"container {name}") from exc

    def remove(self, name: str) -> None:
        # Stop first, so the container's processes get SIGTERM and STOP_TIMEOUT_S to finish: a force
        # remove alone kills them at once. Replacing the engine that way on every update cut its camera
        # probes off mid-session, and the Bambu H2C then refused a new camera session for about two
        # minutes. A container that is already stopped or gone, or a stop Docker refuses, still goes on
        # to the remove below.
        with contextlib.suppress(docker_errors.APIError, requests_errors.RequestException):
            self._api.stop(name, timeout=STOP_TIMEOUT_S)
        try:
            # v=True removes the container's anonymous volumes, the ones an image's VOLUME line creates when
            # nothing is mounted there. Named volumes, where the installer keeps data, are never touched.
            self._api.remove_container(name, force=True, v=True)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"container {name}", conflict="DRIVER_OPERATION_FAILED") from exc

    def inspect(self, name: str) -> ContainerState | None:
        try:
            raw = self._api.inspect_container(name)
        except docker_errors.NotFound:
            return None
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"container {name}") from exc
        state = raw.get("State") or {}
        config = raw.get("Config") or {}
        running = bool(state.get("Running"))
        env = {}
        for item in config.get("Env") or []:
            key, _, value = item.partition("=")
            env[key] = value
        networks = (raw.get("NetworkSettings") or {}).get("Networks") or {}
        return ContainerState(
            name=raw.get("Name", name).lstrip("/"),
            image=config.get("Image", ""),
            labels=dict(config.get("Labels") or {}),
            running=running,
            exit_code=None if running else state.get("ExitCode"),
            restart=((raw.get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name", ""),
            env=env,
            networks=tuple(sorted(networks)),
            health=str((state.get("Health") or {}).get("Status") or ""),
            id=str(raw.get("Id") or ""),
        )

    def list_containers(self, labels: dict[str, str]) -> list[ContainerState]:
        try:
            found = self._api.containers(all=True, filters=_label_filter(labels))
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, "container list") from exc
        states = []
        for item in found:
            name = (item.get("Names") or ["/" + item["Id"]])[0].lstrip("/")
            state = self.inspect(name)
            if state is not None:
                states.append(state)
        return sorted(states, key=lambda s: s.name)

    def exec(
        self, name: str, command: tuple[str, ...], privileged: bool = False, user: str | None = None
    ) -> tuple[int, str]:
        try:
            created = self._api.exec_create(
                name, list(command), stdout=True, stderr=True, privileged=privileged, user=user or ""
            )
            output = self._api.exec_start(created["Id"])
            code = self._api.exec_inspect(created["Id"]).get("ExitCode")
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"exec in {name}") from exc
        text = output.decode("utf-8", errors="replace") if isinstance(output, bytes) else str(output)
        return int(code if code is not None else -1), text

    def address(self, name: str, network: str) -> str:
        try:
            raw = self._api.inspect_container(name)
        except docker_errors.NotFound:
            return ""
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"container {name}") from exc
        found = ((raw.get("NetworkSettings") or {}).get("Networks") or {}).get(network) or {}
        return str(found.get("IPAddress") or "")

    def logs(self, name: str, tail: int = 200) -> str:
        try:
            raw = self._api.logs(name, stdout=True, stderr=True, tail=tail)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"container {name}") from exc
        return raw.decode("utf-8", errors="replace").rstrip("\n")

    def wait(self, name: str, timeout: float = 60) -> int:
        try:
            result = self._api.wait(name, timeout=timeout)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"waiting for container {name}") from exc
        return int(result.get("StatusCode", -1))

    def copy_from(self, name: str, path: str, dest: BinaryIO) -> None:
        try:
            stream, _ = self._api.get_archive(name, path, chunk_size=1 << 20)
            for chunk in stream:
                dest.write(chunk)
        except docker_errors.NotFound as exc:
            raise InstallerError("DRIVER_NOT_FOUND", f"{name}:{path}") from exc
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"copying from {name}") from exc

    def copy_to(self, name: str, path: str, source: BinaryIO) -> None:
        try:
            ok = self._api.put_archive(name, path, source)
        except docker_errors.NotFound as exc:
            raise InstallerError("DRIVER_NOT_FOUND", f"{name}:{path}") from exc
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"copying to {name}") from exc
        if not ok:
            raise InstallerError("DRIVER_OPERATION_FAILED", f"copying to {name}:{path}")

    # Volumes
    def create_volume(self, name: str, labels: dict[str, str]) -> None:
        try:
            self._api.create_volume(name=name, labels=dict(labels))
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"volume {name}") from exc

    def list_volumes(self, labels: dict[str, str]) -> list[VolumeState]:
        try:
            found = self._api.volumes(filters=_label_filter(labels)).get("Volumes") or []
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, "volume list") from exc
        return sorted(
            (VolumeState(v["Name"], dict(v.get("Labels") or {})) for v in found), key=lambda v: v.name
        )

    def remove_volume(self, name: str) -> None:
        try:
            self._api.remove_volume(name)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"volume {name}", conflict="DRIVER_OPERATION_FAILED") from exc

    # Networks
    def create_network(
        self, name: str, labels: dict[str, str], internal: bool = False, subnet: str | None = None
    ) -> None:
        try:
            if any(n.get("Name") == name for n in self._api.networks(names=[name])):
                raise InstallerError("DRIVER_NAME_IN_USE", f"network {name}")
            ipam = IPAMConfig(pool_configs=[IPAMPool(subnet=subnet)]) if subnet else None
            self._api.create_network(name, driver="bridge", labels=dict(labels), internal=internal, ipam=ipam)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"network {name}") from exc

    def list_networks(self, labels: dict[str, str]) -> list[NetworkState]:
        try:
            found = self._api.networks(filters=_label_filter(labels) if labels else None)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, "network list") from exc
        return sorted(
            (
                NetworkState(n["Name"], dict(n.get("Labels") or {}), bool(n.get("Internal")), _ipv4_subnet(n))
                for n in found
            ),
            key=lambda n: n.name,
        )

    def remove_network(self, name: str) -> None:
        try:
            self._api.remove_network(name)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"network {name}", conflict="DRIVER_OPERATION_FAILED") from exc

    def connect(self, network: str, container: str, aliases: tuple[str, ...] = ()) -> None:
        try:
            self._api.connect_container_to_network(container, network, aliases=list(aliases) or None)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"connect {container} to {network}") from exc

    def disconnect(self, network: str, container: str) -> None:
        try:
            self._api.disconnect_container_from_network(container, network, force=True)
        except docker_errors.APIError as exc:
            text = _explain(exc).lower()
            if exc.status_code in (403, 404) or "is not connected" in text:
                return
            raise self._fail(exc, f"disconnect {container} from {network}") from exc
        except requests_errors.RequestException as exc:
            raise self._fail(exc, f"disconnect {container} from {network}") from exc
