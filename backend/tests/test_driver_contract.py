"""One contract, two drivers (decision 44, V0-DRV-03).

Every test taking the ``driver`` fixture runs against the fake in the unit suite and against real Docker
in the e2e-docker suite, so the fake cannot drift from Docker's behaviour.
"""

import io
import re
import tarfile
import uuid

import pytest

from manager.apply import teardown
from manager.driver import (
    INSTALL_LABEL,
    MANAGED_LABEL,
    ContainerSpec,
    Driver,
    Mount,
    install_labels,
)
from manager.driver.fake import FakeDriver
from manager.errors import InstallerError

IMAGE = "alpine:3.20"
MISSING_IMAGE = "openprinthq-test/does-not-exist:never"


def emulate_alpine(spec: ContainerSpec, driver: FakeDriver) -> tuple[int, str] | None:
    if spec.command[:1] == ("sleep",):
        return None
    match = (
        re.fullmatch(r"echo (\w+); exit (\d+)", spec.command[2]) if spec.command[:2] == ("sh", "-c") else None
    )
    if match:
        return int(match.group(2)), match.group(1) + "\n"
    return None


@pytest.fixture(params=["fake", pytest.param("docker", marks=pytest.mark.e2e_docker)])
def driver(request):
    if request.param == "fake":
        return FakeDriver(behaviour=emulate_alpine, unpullable={MISSING_IMAGE})
    return request.getfixturevalue("docker_driver")


@pytest.fixture
def install_id(driver):
    value = f"contract-{uuid.uuid4().hex[:8]}"
    yield value
    teardown(value, driver, remove_data=True)


def _labels(install_id: str) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(install_labels(install_id).items()))


def _code(excinfo) -> str:
    return excinfo.value.code


def _ready(driver: Driver) -> None:
    if not driver.image_present(IMAGE):
        driver.pull(IMAGE)


@pytest.mark.req("V0-DRV-01")
def test_the_interface_covers_what_the_apply_engine_needs():
    from manager.driver.real import DockerDriver

    needed = {
        "pull", "image_present", "create_container", "start", "stop", "remove", "inspect",
        "list_containers", "logs", "wait", "create_volume", "list_volumes", "remove_volume",
        "create_network", "list_networks", "remove_network", "connect",
    }  # fmt: skip
    assert needed <= Driver.__abstractmethods__
    assert not FakeDriver.__abstractmethods__
    assert not DockerDriver.__abstractmethods__


@pytest.mark.req("V0-DRV-02")
def test_the_fake_records_every_call_in_order():
    fake = FakeDriver(images={IMAGE})
    fake.create_network("n1", {})
    fake.create_container(ContainerSpec(name="c1", image=IMAGE, network="n1"))
    fake.start("c1")
    assert fake.calls == [("create_network", "n1"), ("create_container", "c1"), ("start", "c1")]


@pytest.mark.req("V0-DRV-02")
def test_the_fake_returns_scripted_state():
    fake = FakeDriver(images={IMAGE}, behaviour=lambda spec, d: (7, "scripted output\n"))
    assert fake.image_present(IMAGE) and not fake.image_present("other:1")
    fake.create_container(ContainerSpec(name="job", image=IMAGE))
    fake.start("job")
    assert fake.wait("job") == 7
    assert fake.logs("job") == "scripted output"


@pytest.mark.req("V0-DRV-02")
def test_the_fake_fails_a_named_call_with_a_named_error_then_recovers():
    fake = FakeDriver(images={IMAGE})
    fake.create_container(ContainerSpec(name="c1", image=IMAGE))
    fake.fail_on("start", "c1", code="DRIVER_DOCKER_UNAVAILABLE")
    with pytest.raises(InstallerError) as excinfo:
        fake.start("c1")
    assert _code(excinfo) == "DRIVER_DOCKER_UNAVAILABLE"
    assert fake.inspect("c1").running is False
    fake.start("c1")
    assert fake.inspect("c1").running is True


@pytest.mark.req("V0-DRV-03")
def test_container_lifecycle(driver, install_id):
    _ready(driver)
    name = f"ahi-{install_id}-sleeper"
    driver.create_container(
        ContainerSpec(name=name, image=IMAGE, command=("sleep", "300"), labels=_labels(install_id))
    )
    driver.start(name)
    state = driver.inspect(name)
    assert state.running is True
    assert state.restart == "unless-stopped"
    assert state.labels[INSTALL_LABEL] == install_id
    assert [c.name for c in driver.list_containers({INSTALL_LABEL: install_id})] == [name]
    driver.stop(name)
    assert driver.inspect(name).running is False
    driver.remove(name)
    assert driver.inspect(name) is None


@pytest.mark.req("V0-DRV-03")
def test_a_one_shot_container_reports_exit_code_and_logs(driver, install_id):
    _ready(driver)
    name = f"ahi-{install_id}-job"
    spec = ContainerSpec(
        name=name,
        image=IMAGE,
        command=("sh", "-c", "echo hello; exit 3"),
        labels=_labels(install_id),
        restart="no",
    )
    driver.create_container(spec)
    driver.start(name)
    assert driver.wait(name, timeout=30) == 3
    assert "hello" in driver.logs(name)


@pytest.mark.req("V0-DRV-03")
def test_creating_a_container_needs_the_image_present(driver, install_id):
    with pytest.raises(InstallerError) as excinfo:
        driver.create_container(ContainerSpec(name=f"ahi-{install_id}-x", image=MISSING_IMAGE))
    assert _code(excinfo) == "DRIVER_IMAGE_NOT_FOUND"


@pytest.mark.req("V0-DRV-03")
def test_pulling_a_missing_image_fails(driver):
    with pytest.raises(InstallerError) as excinfo:
        driver.pull(MISSING_IMAGE)
    assert _code(excinfo) == "DRIVER_PULL_FAILED"


@pytest.mark.req("V0-DRV-03")
def test_container_names_are_unique(driver, install_id):
    _ready(driver)
    spec = ContainerSpec(
        name=f"ahi-{install_id}-dup", image=IMAGE, command=("sleep", "300"), labels=_labels(install_id)
    )
    driver.create_container(spec)
    with pytest.raises(InstallerError) as excinfo:
        driver.create_container(spec)
    assert _code(excinfo) == "DRIVER_NAME_IN_USE"


@pytest.mark.req("V0-DRV-03")
def test_volumes_are_idempotent_and_protected_while_in_use(driver, install_id):
    _ready(driver)
    labels = install_labels(install_id)
    volume = f"ahi-{install_id}-vol"
    driver.create_volume(volume, labels)
    driver.create_volume(volume, labels)  # creating an existing volume is not an error
    assert [v.name for v in driver.list_volumes({INSTALL_LABEL: install_id})] == [volume]
    name = f"ahi-{install_id}-user"
    driver.create_container(
        ContainerSpec(
            name=name,
            image=IMAGE,
            command=("sleep", "300"),
            mounts=(Mount(volume=volume, target="/data"),),
            labels=_labels(install_id),
        )
    )
    with pytest.raises(InstallerError) as excinfo:
        driver.remove_volume(volume)
    assert _code(excinfo) == "DRIVER_OPERATION_FAILED"
    driver.remove(name)
    driver.remove_volume(volume)
    assert driver.list_volumes({INSTALL_LABEL: install_id}) == []


@pytest.mark.req("V0-DRV-03")
def test_networks_carry_aliases_and_are_protected_while_in_use(driver, install_id):
    _ready(driver)
    network = f"ahi-{install_id}-net"
    driver.create_network(network, install_labels(install_id))
    with pytest.raises(InstallerError) as excinfo:
        driver.create_network(network, install_labels(install_id))
    assert _code(excinfo) == "DRIVER_NAME_IN_USE"
    name = f"ahi-{install_id}-svc"
    driver.create_container(
        ContainerSpec(
            name=name,
            image=IMAGE,
            command=("sleep", "300"),
            network=network,
            aliases=("svc",),
            labels=_labels(install_id),
        )
    )
    driver.start(name)
    assert network in driver.inspect(name).networks
    with pytest.raises(InstallerError) as excinfo:
        driver.remove_network(network)
    assert _code(excinfo) == "DRIVER_OPERATION_FAILED"
    driver.remove(name)
    driver.remove_network(network)
    assert driver.list_networks({INSTALL_LABEL: install_id}) == []


@pytest.mark.req("V2-ORCA-06")
def test_a_network_can_be_internal_and_a_container_on_two_networks(driver, install_id):
    _ready(driver)
    labels = install_labels(install_id)
    stack, own = f"ahi-{install_id}-net", f"ahi-{install_id}-own-net"
    driver.create_network(stack, labels)
    driver.create_network(own, labels, internal=True)
    found = {n.name: n for n in driver.list_networks({INSTALL_LABEL: install_id})}
    assert found[own].internal is True and found[stack].internal is False
    assert "/" in found[own].subnet and ":" not in found[own].subnet
    name = f"ahi-{install_id}-two"
    driver.create_container(
        ContainerSpec(
            name=name,
            image=IMAGE,
            command=("sleep", "300"),
            network=stack,
            aliases=("two",),
            extra_networks=((own, ("hub.example.test",)),),
            labels=_labels(install_id),
        )
    )
    driver.start(name)
    assert set(driver.inspect(name).networks) == {stack, own}
    driver.remove(name)
    driver.remove_network(own)
    driver.remove_network(stack)
    assert driver.list_networks({INSTALL_LABEL: install_id}) == []


@pytest.mark.req("V0-DRV-03")
def test_operations_on_a_missing_container(driver):
    missing = f"ahi-missing-{uuid.uuid4().hex[:8]}"
    assert driver.inspect(missing) is None
    with pytest.raises(InstallerError) as excinfo:
        driver.start(missing)
    assert _code(excinfo) == "DRIVER_NOT_FOUND"


@pytest.mark.req("V0-DRV-05")
def test_teardown_only_touches_resources_labelled_for_its_install(driver, install_id):
    _ready(driver)
    ours = f"ahi-{install_id}-ours"
    foreign = f"not-ours-{uuid.uuid4().hex[:8]}"
    driver.create_container(
        ContainerSpec(name=ours, image=IMAGE, command=("sleep", "300"), labels=_labels(install_id))
    )
    driver.create_container(ContainerSpec(name=foreign, image=IMAGE, command=("sleep", "300")))
    try:
        assert ours in teardown(install_id, driver, remove_data=True)[0]
        assert driver.inspect(ours) is None
        foreign_state = driver.inspect(foreign)
        assert foreign_state is not None
        assert MANAGED_LABEL not in foreign_state.labels
    finally:
        driver.remove(foreign)


def _tar(files: dict[str, tuple[bytes, int, int]]) -> io.BytesIO:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, (data, uid, mode) in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.uid, info.gid, info.mode = len(data), uid, uid, mode
            tar.addfile(info, io.BytesIO(data))
    out.seek(0)
    return out


def _untar(raw: bytes) -> dict[str, tuple[bytes, int, int]]:
    found = {}
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        for info in tar.getmembers():
            if info.isfile():
                found[info.name] = (tar.extractfile(info).read(), info.uid, info.mode & 0o777)
    return found


@pytest.mark.req("V1-BACK-01", "V1-BACK-04")
def test_files_copy_into_and_out_of_volumes_with_their_owners_in_stopped_containers(driver, install_id):
    """What backups rely on: a volume's files come out of a container that never ran, and go back into a
    fresh volume the same, owners and modes included."""
    _ready(driver)
    labels = install_labels(install_id)
    volume = f"ahi-{install_id}-data"
    driver.create_volume(volume, labels)
    writer, reader = f"ahi-{install_id}-writer", f"ahi-{install_id}-reader"
    for name, read_only in ((writer, False), (reader, True)):
        driver.create_container(
            ContainerSpec(
                name=name,
                image=IMAGE,
                command=("true",),
                mounts=(Mount(volume=volume, target="/v", read_only=read_only),),
                labels=_labels(install_id),
                restart="no",
            )
        )
    files = {"v/spoolman.db": (b"spools", 1000, 0o640), "v/deep/er/file.txt": (b"x", 70, 0o600)}
    driver.copy_to(writer, "/", _tar(files))
    out = io.BytesIO()
    driver.copy_from(reader, "/v", out)
    assert _untar(out.getvalue()) == files
    # A read-only mount refuses writes, and a path that is not there is not found.
    with pytest.raises(InstallerError):
        driver.copy_to(reader, "/v", _tar({"new": (b"no", 0, 0o644)}))
    with pytest.raises(InstallerError) as excinfo:
        driver.copy_from(reader, "/v/missing", io.BytesIO())
    assert _code(excinfo) == "DRIVER_NOT_FOUND"
    # A container's own files can be copied in before it starts.
    driver.copy_to(writer, "/tmp", _tar({"in.dump": (b"dump", 0, 0o644)}))
    out = io.BytesIO()
    driver.copy_from(writer, "/tmp/in.dump", out)
    assert _untar(out.getvalue()) == {"in.dump": (b"dump", 0, 0o644)}


@pytest.mark.req("V2-ORCA-09")
def test_a_folder_of_a_volume_a_fixed_subnet_a_memory_limit_exec_and_an_address(driver, install_id):
    """What people's OrcaSlicer desktops rely on: a container mounts one folder of a volume and sees nothing
    else of it, a network takes the subnet it is given, and the manager reads a running container's own state
    and its address."""
    _ready(driver)
    labels = install_labels(install_id)
    volume, net = f"ahi-{install_id}-shared", f"ahi-{install_id}-desk-net"
    driver.create_volume(volume, labels)
    seed = f"ahi-{install_id}-seed"
    driver.create_container(
        ContainerSpec(
            name=seed,
            image=IMAGE,
            command=("true",),
            mounts=(Mount(volume, "/v"),),
            labels=_labels(install_id),
            restart="no",
        )  # fmt: skip
    )
    driver.copy_to(seed, "/", _tar({"v/mine/a.txt": (b"a", 0, 0o644), "v/theirs/b.txt": (b"b", 0, 0o644)}))
    driver.remove(seed)
    driver.create_network(net, labels, internal=True, subnet="198.51.100.240/28")
    assert {n.name: n.subnet for n in driver.list_networks({INSTALL_LABEL: install_id})}[
        net
    ] == "198.51.100.240/28"
    name = f"ahi-{install_id}-desk"
    driver.create_container(
        ContainerSpec(
            name=name,
            image=IMAGE,
            command=("sleep", "300"),
            network=net,
            mounts=(Mount(volume, "/out", subpath="mine"),),
            labels=_labels(install_id),
            restart="no",
            memory=256 * 1024 * 1024,
        )  # fmt: skip
    )
    driver.start(name)
    address = driver.address(name, net)
    if isinstance(driver, FakeDriver):
        driver.exec_answers[name] = lambda command: (0, "a.txt\n")
    else:
        assert address.startswith("198.51.100.24"), address
    assert driver.address(name, "not-a-network") == ""
    code, out = driver.exec(name, ("ls", "/out"))
    assert code == 0 and out.split() == ["a.txt"]
    driver.remove(name)
    driver.remove_network(net)
