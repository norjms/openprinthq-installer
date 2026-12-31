"""The apply engine: plan in, stack out, idempotently and resumably (decision 3).

``desired_stack`` turns a plan into the networks, volumes and containers it implies. ``apply_plan`` makes
Docker match that, changing only what differs, so applying twice changes nothing the second time, and an
apply that failed partway completes on the next run without repeating finished work.

Which containers a managed component becomes comes from a catalogue passed in by the caller. v0 has no
production components (they arrive in v1), so the tests supply a small demo catalogue.
"""

import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field

from manager import gpu
from manager.desktop_mounts import DesktopMount, volume_name
from manager.driver.base import (
    COMPONENT_LABEL,
    DEFAULT_RESTART,
    DESKTOP_LABEL,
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

# How long to wait for a container Docker is still making (_create): 30 seconds in all.
MAKING_WAITS = (1,) * 30


@dataclass(frozen=True)
class ServiceTemplate:
    name: str  # also the service's DNS alias on the stack network
    # The image, or how the plan chooses it (the OrcaSlicer images, V2-ORCA-17).
    image: str | Callable[[Plan], str]
    command: tuple[str, ...] = ()
    env: Callable[[Plan], dict[str, str]] = lambda plan: {}
    # Environment built from the secret store, such as a database password. Kept apart from ``env`` so a
    # template states plainly which of its values are secrets.
    secret_env: Callable[[Plan, SecretStore], dict[str, str]] = lambda plan, secrets: {}
    volumes: tuple[tuple[str, str], ...] = ()  # (volume suffix, mount target)
    # Another component's volume, mounted read-only: (component, volume suffix, mount target). The model
    # library reads the hub's library this way (round 34); the hub stays the only writer.
    shared_volumes: tuple[tuple[str, str, str], ...] = ()
    # Mounts named by source rather than by this component's suffix, read-write or read-only as each says:
    # the OrcaSlicer desktop's (manager.desktop_mounts) and the hub worker's outbox (V2-ORCA-07).
    mounts: "Callable[[Plan, SecretStore], Sequence[DesktopMount]]" = lambda plan, secrets: ()
    # (host port, container port), fixed or worked out from the plan.
    ports: tuple[tuple[int, int], ...] | Callable[[Plan], tuple[tuple[int, int], ...]] = ()
    # More names on the stack network beyond the service's own, such as the hub's public host name on the
    # proxy, so that inside the stack that name reaches the proxy just as it does from outside.
    extra_aliases: Callable[[Plan], tuple[str, ...]] = lambda plan: ()
    # False turns off the health check the image declares (see ContainerSpec.no_healthcheck).
    image_healthcheck: bool = True
    # Shared memory in bytes, when Docker's 64 MB default is too small (see ContainerSpec.shm_size).
    shm_size: int | None = None
    # A network of the component's own (see ComponentTemplate.networks), by its suffix, which the service is
    # on instead of the stack network, so it reaches nothing there (V2-ORCA-06).
    network: str | None = None
    # Networks of other components the service joins as well, by suffix, each with the service's aliases
    # there: the proxy on the OrcaSlicer desktop's network, under the hub's name (V2-ORCA-06).
    extra_networks: Callable[[Plan], tuple[tuple[str, tuple[str, ...]], ...]] = lambda plan: ()
    # Whether the plan has this service at all: the shared OrcaSlicer desktop only when people share one
    # (V2-ORCA-09).
    when: Callable[[Plan], bool] = lambda plan: True
    # The program it runs, when not the image's own, and its capabilities and namespace settings: the
    # OrcaSlicer desktops' router (V2-ORCA-13).
    entrypoint: tuple[str, ...] | None = None
    cap_drop: tuple[str, ...] = ()
    cap_add: tuple[str, ...] = ()
    sysctls: tuple[tuple[str, str], ...] = ()
    # It may use the host's graphics card when the manager is told to give it (V2-ORCA-16, manager.gpu).
    gpu: bool = False


@dataclass(frozen=True)
class NetworkTemplate:
    """A network a component has to itself, beside the stack network. ``internal`` gives it no route out of
    the machine. ``when`` says whether the plan has it, as for services."""

    suffix: str
    internal: bool = True
    when: Callable[[Plan], bool] = lambda plan: True


@dataclass(frozen=True)
class ComponentTemplate:
    services: tuple[ServiceTemplate, ...]
    networks: tuple[NetworkTemplate, ...] = ()


Catalogue = Mapping[str, ComponentTemplate]


@dataclass(frozen=True)
class DesiredStack:
    network: str | None
    volumes: tuple[str, ...]
    containers: tuple[ContainerSpec, ...]
    # The installation's other networks, as (name, internal): those its managed components have to themselves.
    networks: tuple[tuple[str, bool], ...] = ()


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


def own_network_name(plan: Plan, suffix: str) -> str:
    """A network one component has to itself, such as the OrcaSlicer desktop's (V2-ORCA-06)."""
    return f"{prefix(plan)}-{suffix}-net"


def own_networks(plan: Plan, catalogue: Catalogue) -> dict[str, bool]:
    """Every network of a managed component's own, by name, with whether it is internal. Whatever the scope
    of an apply, so a component that joins another's network finds it there."""
    out: dict[str, bool] = {}
    for comp_name in plan.managed():
        template = catalogue.get(comp_name)
        for net in template.networks if template is not None else ():
            if net.when(plan):
                out[own_network_name(plan, net.suffix)] = net.internal
    return out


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
    own = own_networks(plan, catalogue)

    def joined(suffix: str) -> str:
        name = own_network_name(plan, suffix)
        if name not in own:
            raise InstallerError("APPLY_INTERNAL_ERROR", f"no network {suffix} in this plan")
        return name

    for comp_name in plan.managed():
        if scope is not None and comp_name not in scope:
            continue
        template = catalogue.get(comp_name)
        if template is None:
            raise InstallerError("APPLY_UNKNOWN_COMPONENT", comp_name)
        for service in template.services:
            if not service.when(plan):
                continue
            mounts = []
            for suffix, target in service.volumes:
                volume = f"{base}-{comp_name}-{suffix}"
                volumes.append(volume)
                mounts.append(Mount(volume=volume, target=target))
            for owner, suffix, target in service.shared_volumes:
                volume = f"{base}-{owner}-{suffix}"
                volumes.append(volume)
                mounts.append(Mount(volume=volume, target=target, read_only=True))
            for m in service.mounts(plan, secrets):
                if m.subpath:
                    # A folder of a volume is a person's own desktop's (step 2), never part of a plan's stack.
                    raise InstallerError("APPLY_INTERNAL_ERROR", f"subpath mount {m.source} in a stack")
                volume = volume_name(plan, m.source)
                volumes.append(volume)
                mounts.append(Mount(volume=volume, target=m.target, read_only=m.read_only))
            spec = ContainerSpec(
                name=f"{base}-{comp_name}-{service.name}",
                image=service.image(plan) if callable(service.image) else service.image,
                command=service.command,
                env=tuple(
                    sorted(
                        {
                            **service.env(plan),
                            **service.secret_env(plan, secrets),
                            **(gpu.env(gpu.desktop_gpu()) if service.gpu else {}),
                        }.items()
                    )
                ),
                network=joined(service.network) if service.network else network,
                aliases=(service.name, *service.extra_aliases(plan)),
                extra_networks=tuple(
                    (joined(suffix), tuple(aliases)) for suffix, aliases in service.extra_networks(plan)
                ),
                mounts=tuple(mounts),
                labels=tuple(sorted({**labels, COMPONENT_LABEL: comp_name}.items())),
                restart=DEFAULT_RESTART,
                ports=service.ports(plan) if callable(service.ports) else service.ports,
                no_healthcheck=not service.image_healthcheck,
                shm_size=service.shm_size,
                entrypoint=service.entrypoint,
                cap_drop=service.cap_drop,
                cap_add=service.cap_add,
                sysctls=service.sysctls,
                gpus=gpu.desktop_gpu() if service.gpu else None,
            )
            containers.append(spec.with_spec_label())
    if scope is not None:
        # A scoped apply always has the network: other components may already be on it.
        return DesiredStack(
            network, tuple(sorted(set(volumes))), tuple(containers), tuple(sorted(own.items()))
        )
    return DesiredStack(
        network=network if containers else None,
        volumes=tuple(sorted(set(volumes))),
        containers=tuple(containers),
        networks=tuple(sorted(own.items())) if containers else (),
    )


def _misplaced(spec: ContainerSpec, networks: tuple[str, ...], stack: str) -> bool:
    """A container not on the networks its spec names, or on the stack network when its spec keeps it off,
    such as an OrcaSlicer desktop from before it had a network of its own (V2-ORCA-06), or one detached from
    a network that was made again."""
    wanted = {name for name in (spec.network, *(n for n, _ in spec.extra_networks)) if name}
    on = set(networks)
    return not wanted <= on or (spec.network not in (None, stack) and stack in on)


def _drop_network(driver: Driver, selector: dict[str, str], name: str) -> None:
    """Detach this installation's containers from a network, then remove it."""
    for container in driver.list_containers(selector):
        if name in container.networks:
            driver.disconnect(name, container.name)
    driver.remove_network(name)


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

    # With no stack network wanted there are no others either; the end of this removes what is left.
    networks = {n.name: n for n in driver.list_networks(selector)} if desired.network is not None else {}
    if desired.network is not None:
        if desired.network not in networks:
            driver.create_network(desired.network, labels)
            result.changes.append(f"create network {desired.network}")
    own = dict(desired.networks)
    dropped = set()
    for name, current_net in networks.items():
        if DESKTOP_LABEL in current_net.labels:
            continue  # a person's desktop's network: the manager's desktops keep it (V2-ORCA-09)
        # A component's own network it no longer has, or one made otherwise than it should be (internal or
        # not), goes; its containers are replaced below, onto the networks their specs name.
        if name == network_name(plan) or (name in own and current_net.internal == own[name]):
            continue
        if name in own or desired.network is not None:
            _drop_network(driver, selector, name)
            dropped.add(name)
            result.changes.append(f"remove network {name}")
    for name, internal in desired.networks:
        if name not in networks or name in dropped:
            driver.create_network(name, labels, internal=internal)
            result.changes.append(f"create network {name}")

    existing_volumes = {v.name for v in driver.list_volumes(selector)}
    for volume in desired.volumes:
        if volume not in existing_volumes:
            driver.create_volume(volume, labels)
            result.changes.append(f"create volume {volume}")

    existing = {
        c.name: c
        for c in driver.list_containers(selector)
        if (scope is None or c.labels.get(COMPONENT_LABEL) in scope) and DESKTOP_LABEL not in c.labels
    }
    wanted = {spec.name for spec in desired.containers}

    # A component moved to "connect" or "skip" no longer has containers here. Its volumes are data and
    # are never removed by apply; only an explicit teardown with data removes them.
    for name in sorted(set(existing) - wanted):
        driver.remove(name)
        result.changes.append(f"remove container {name}")

    for spec in desired.containers:
        current = existing.get(spec.name)
        if current is not None and (
            current.labels.get(SPEC_LABEL) != spec.spec_hash()
            or _misplaced(spec, current.networks, network_name(plan))
        ):
            driver.remove(spec.name)
            result.changes.append(f"replace container {spec.name}")
            current = None
        if current is None:
            if not driver.image_present(spec.image):
                driver.pull(spec.image)
                result.changes.append(f"pull {spec.image}")
            _create(driver, spec, selector)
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


def _create(driver: Driver, spec: ContainerSpec, selector: dict[str, str]) -> None:
    """Make a container. When the manager restarts while Docker is making one, Docker finishes it: the name is
    taken before the container shows in a list, and it may lack its other networks. One of this installation's
    own that turns up that way is taken away and made whole."""
    for wait in (*MAKING_WAITS, None):
        try:
            return driver.create_container(spec)
        except InstallerError as exc:
            if exc.code != "DRIVER_NAME_IN_USE" or wait is None:
                raise
        if any(c.name == spec.name for c in driver.list_containers(selector)):
            driver.remove(spec.name)
        else:
            time.sleep(wait)


def teardown(
    install_id: str,
    driver: Driver,
    remove_data: bool = False,
    detach: tuple[str, ...] = (),
    keep: Collection[str] = (),
) -> list[str]:
    """Remove everything labelled with this install ID; volumes only when ``remove_data`` is set, and never
    those named in ``keep`` (manager.backups.kept_volumes).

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
            if volume.name in keep:
                continue
            driver.remove_volume(volume.name)
            removed.append(f"volume {volume.name}")
    return removed
