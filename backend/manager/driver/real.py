"""The real Driver, over the Docker Engine API.

This is the only module in the manager that imports the Docker client or opens the socket (V0-DRV-04).
Keeping socket handling here makes it one auditable place. Docker's errors are translated into catalogue
codes so the rest of the installer never sees a Docker exception.
"""

import docker
from docker import errors as docker_errors
from requests import exceptions as requests_errors

from manager.driver.base import (
    ContainerSpec,
    ContainerState,
    Driver,
    NetworkState,
    VolumeState,
)
from manager.errors import InstallerError


def _label_filter(labels: dict[str, str]) -> dict[str, list[str]]:
    return {"label": [f"{k}={v}" for k, v in sorted(labels.items())]}


def _explain(exc: Exception) -> str:
    return getattr(exc, "explanation", None) or str(exc)


def _split_image(image: str) -> tuple[str, str]:
    name, _, tag = image.rpartition(":")
    if not name or "/" in tag:
        return image, "latest"
    return name, tag


class DockerDriver(Driver):
    def __init__(self, base_url: str | None = None, timeout: int = 120) -> None:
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

    # Images
    def pull(self, image: str) -> None:
        repo, tag = _split_image(image)
        try:
            self._api.pull(repo, tag=tag)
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

    # Containers
    def create_container(self, spec: ContainerSpec) -> None:
        api = self._api
        try:
            host_config = api.create_host_config(
                restart_policy={"Name": spec.restart},
                binds={m.volume: {"bind": m.target, "mode": "rw"} for m in spec.mounts},
                network_mode=spec.network,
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
                volumes=[m.target for m in spec.mounts] or None,
                host_config=host_config,
                networking_config=networking_config,
                detach=True,
            )
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            if isinstance(exc, docker_errors.NotFound) and "image" in _explain(exc).lower():
                raise InstallerError("DRIVER_IMAGE_NOT_FOUND", spec.image) from exc
            raise self._fail(exc, f"container {spec.name}") from exc

    def start(self, name: str) -> None:
        try:
            self._api.start(name)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"container {name}") from exc

    def stop(self, name: str) -> None:
        try:
            self._api.stop(name, timeout=10)
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"container {name}") from exc

    def remove(self, name: str) -> None:
        try:
            self._api.remove_container(name, force=True, v=False)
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
    def create_network(self, name: str, labels: dict[str, str]) -> None:
        try:
            if any(n.get("Name") == name for n in self._api.networks(names=[name])):
                raise InstallerError("DRIVER_NAME_IN_USE", f"network {name}")
            self._api.create_network(name, driver="bridge", labels=dict(labels))
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, f"network {name}") from exc

    def list_networks(self, labels: dict[str, str]) -> list[NetworkState]:
        try:
            found = self._api.networks(filters=_label_filter(labels))
        except (docker_errors.APIError, requests_errors.RequestException) as exc:
            raise self._fail(exc, "network list") from exc
        return sorted(
            (NetworkState(n["Name"], dict(n.get("Labels") or {})) for n in found), key=lambda n: n.name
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
