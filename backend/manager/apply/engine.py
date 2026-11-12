"""The apply engine: plan in, stack out, idempotently and resumably (decision 3).

``desired_stack`` turns a plan into the network, volumes and containers it implies. ``apply_plan`` makes
Docker match that, changing only what differs, so applying twice changes nothing the second time, and an
apply that failed partway completes on the next run without repeating finished work.

Which containers a managed component becomes comes from a catalogue passed in by the caller. v0 has no
production components (they arrive in v1), so the tests supply a small demo catalogue.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from manager.driver.base import (
    COMPONENT_LABEL,
    DEFAULT_RESTART,
    INSTALL_LABEL,
    SPEC_LABEL,
    ContainerSpec,
    Driver,
    Mount,
    install_labels,
)
from manager.errors import InstallerError
from manager.plan.models import Plan
from manager.secrets import SecretStore


@dataclass(frozen=True)
class ServiceTemplate:
    name: str  # also the service's DNS alias on the stack network
    image: str
    command: tuple[str, ...] = ()
    env: Callable[[Plan], dict[str, str]] = lambda plan: {}
    # Environment built from the secret store, such as a database password. Kept apart from ``env`` so a
    # template states plainly which of its values are secrets.
    secret_env: Callable[[Plan, SecretStore], dict[str, str]] = lambda plan, secrets: {}
    volumes: tuple[tuple[str, str], ...] = ()  # (volume suffix, mount target)
    # Another component's volume, mounted read-only: (component, volume suffix, mount target). The model
    # library reads the hub's library this way (round 34); the hub stays the only writer.
    shared_volumes: tuple[tuple[str, str, str], ...] = ()
    # (host port, container port), fixed or worked out from the plan.
    ports: tuple[tuple[int, int], ...] | Callable[[Plan], tuple[tuple[int, int], ...]] = ()
    # More names on the stack network beyond the service's own, such as the hub's public host name on the
    # proxy, so that inside the stack that name reaches the proxy just as it does from outside.
    extra_aliases: Callable[[Plan], tuple[str, ...]] = lambda plan: ()
    # False turns off the health check the image declares (see ContainerSpec.no_healthcheck).
    image_healthcheck: bool = True
    # Shared memory in bytes, when Docker's 64 MB default is too small (see ContainerSpec.shm_size).
    shm_size: int | None = None


@dataclass(frozen=True)
class ComponentTemplate:
    services: tuple[ServiceTemplate, ...]


Catalogue = Mapping[str, ComponentTemplate]


@dataclass(frozen=True)
class DesiredStack:
    network: str | None
    volumes: tuple[str, ...]
    containers: tuple[ContainerSpec, ...]


@dataclass
class ApplyResult:
    changes: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.changes)


def prefix(plan: Plan) -> str:
    return f"ahi-{plan.install_id}"


def network_name(plan: Plan) -> str:
    return f"{prefix(plan)}-net"


def container_name(plan: Plan, component: str, service: str) -> str:
    return f"{prefix(plan)}-{component}-{service}"


def desired_stack(
    plan: Plan,
    catalogue: Catalogue,
    secrets: SecretStore | None = None,
    scope: frozenset[str] | None = None,
) -> DesiredStack:
    """The stack a plan implies. ``scope`` limits it to some managed components, so apply can bring the
    stack up in order (the database before the hub) without disturbing the components outside it."""
    base = prefix(plan)
    labels = install_labels(plan.install_id)
    network = network_name(plan)
    secrets = secrets if secrets is not None else SecretStore()
    volumes: list[str] = []
    containers: list[ContainerSpec] = []
    for comp_name in plan.managed():
        if scope is not None and comp_name not in scope:
            continue
        template = catalogue.get(comp_name)
        if template is None:
            raise InstallerError("APPLY_UNKNOWN_COMPONENT", comp_name)
        for service in template.services:
            mounts = []
            for suffix, target in service.volumes:
                volume = f"{base}-{comp_name}-{suffix}"
                volumes.append(volume)
                mounts.append(Mount(volume=volume, target=target))
            for owner, suffix, target in service.shared_volumes:
                volume = f"{base}-{owner}-{suffix}"
                volumes.append(volume)
                mounts.append(Mount(volume=volume, target=target, read_only=True))
            spec = ContainerSpec(
                name=f"{base}-{comp_name}-{service.name}",
                image=service.image,
                command=service.command,
                env=tuple(sorted({**service.env(plan), **service.secret_env(plan, secrets)}.items())),
                network=network,
                aliases=(service.name, *service.extra_aliases(plan)),
                mounts=tuple(mounts),
                labels=tuple(sorted({**labels, COMPONENT_LABEL: comp_name}.items())),
                restart=DEFAULT_RESTART,
                ports=service.ports(plan) if callable(service.ports) else service.ports,
                no_healthcheck=not service.image_healthcheck,
                shm_size=service.shm_size,
            )
            containers.append(spec.with_spec_label())
    if scope is not None:
        # A scoped apply always has the network: other components may already be on it.
        return DesiredStack(network, tuple(sorted(set(volumes))), tuple(containers))
    return DesiredStack(
        network=network if containers else None,
        volumes=tuple(sorted(set(volumes))),
        containers=tuple(containers),
    )


def apply_plan(
    plan: Plan,
    driver: Driver,
    catalogue: Catalogue,
    secrets: SecretStore | None = None,
    scope: frozenset[str] | None = None,
) -> ApplyResult:
    desired = desired_stack(plan, catalogue, secrets, scope)
    selector = {INSTALL_LABEL: plan.install_id}
    labels = install_labels(plan.install_id)
    result = ApplyResult()

    if desired.network is not None:
        if desired.network not in {n.name for n in driver.list_networks(selector)}:
            driver.create_network(desired.network, labels)
            result.changes.append(f"create network {desired.network}")

    existing_volumes = {v.name for v in driver.list_volumes(selector)}
    for volume in desired.volumes:
        if volume not in existing_volumes:
            driver.create_volume(volume, labels)
            result.changes.append(f"create volume {volume}")

    existing = {
        c.name: c
        for c in driver.list_containers(selector)
        if scope is None or c.labels.get(COMPONENT_LABEL) in scope
    }
    wanted = {spec.name for spec in desired.containers}

    # A component moved to "connect" or "skip" no longer has containers here. Its volumes are data and
    # are never removed by apply; only an explicit teardown with data removes them.
    for name in sorted(set(existing) - wanted):
        driver.remove(name)
        result.changes.append(f"remove container {name}")

    for spec in desired.containers:
        current = existing.get(spec.name)
        if current is not None and current.labels.get(SPEC_LABEL) != spec.spec_hash():
            driver.remove(spec.name)
            result.changes.append(f"replace container {spec.name}")
            current = None
        if current is None:
            if not driver.image_present(spec.image):
                driver.pull(spec.image)
                result.changes.append(f"pull {spec.image}")
            driver.create_container(spec)
            result.changes.append(f"create container {spec.name}")
            running = False
        else:
            running = current.running
        if not running:
            driver.start(spec.name)
            result.changes.append(f"start container {spec.name}")

    if desired.network is None and scope is None:
        for network in driver.list_networks(selector):
            driver.remove_network(network.name)
            result.changes.append(f"remove network {network.name}")
    return result


def teardown(
    install_id: str, driver: Driver, remove_data: bool = False, detach: tuple[str, ...] = ()
) -> list[str]:
    """Remove everything labelled with this install ID; volumes only when ``remove_data`` is set.

    ``detach`` names containers the installer did not create but joined to the stack network, such as the
    manager itself, which are detached rather than removed.
    """
    selector = {INSTALL_LABEL: install_id}
    removed = []
    for container in driver.list_containers(selector):
        driver.remove(container.name)
        removed.append(f"container {container.name}")
    for network in driver.list_networks(selector):
        for name in detach:
            driver.disconnect(network.name, name)
        driver.remove_network(network.name)
        removed.append(f"network {network.name}")
    if remove_data:
        for volume in driver.list_volumes(selector):
            driver.remove_volume(volume.name)
            removed.append(f"volume {volume.name}")
    return removed
