"""A trivial two-container stack for tests: a web container and a key-value store with a volume.

The web container serves the plan's hub hostname, so a test can tell from outside which hostname the stack
was built for, which is how the restore-to-a-new-hostname tests check their result. All three images are
pulled at test time, never bundled.
"""

import time
from urllib.parse import urlsplit

from manager.apply import ComponentTemplate, ServiceTemplate
from manager.driver import ContainerSpec, Driver, install_labels
from manager.driver.fake import FakeDriver
from manager.plan import Plan

WEB_IMAGE = "nginx:1.27-alpine"
KV_IMAGE = "redis:7-alpine"
PROBE_IMAGE = "alpine:3.20"

WEB_COMMAND = (
    "sh",
    "-c",
    'echo "$PUBLIC_HOST" > /usr/share/nginx/html/index.html && exec nginx -g "daemon off;"',
)


def _web_env(plan: Plan) -> dict[str, str]:
    return {"PUBLIC_HOST": plan.hostnames["hub"]}


DEMO_CATALOGUE = {
    "demo": ComponentTemplate(
        services=(
            ServiceTemplate(name="web", image=WEB_IMAGE, command=WEB_COMMAND, env=_web_env),
            ServiceTemplate(
                name="kv",
                image=KV_IMAGE,
                command=("redis-server", "--appendonly", "yes"),
                volumes=(("data", "/data"),),
            ),
        )
    )
}


def fake_world(spec: ContainerSpec, driver: FakeDriver) -> tuple[int, str] | None:
    """What the demo images do when the fake driver starts them."""
    if spec.image == PROBE_IMAGE and spec.command[:2] == ("wget", "-qO-"):
        host = urlsplit(spec.command[2]).hostname or ""
        target = driver.resolve(spec.network, host) if spec.network else None
        if target is None:
            return 1, f"wget: bad address '{host}'"
        return 0, target.env.get("PUBLIC_HOST", "") + "\n"
    if spec.image == KV_IMAGE and spec.command[:1] == ("redis-cli",):
        host = spec.command[spec.command.index("-h") + 1]
        if spec.network and driver.resolve(spec.network, host):
            return 0, "PONG\n"
        return 1, f"Could not connect to Redis at {host}:6379"
    return None  # the services themselves run until stopped


def probe(driver: Driver, plan: Plan, image: str, command: tuple[str, ...], suffix: str) -> tuple[int, str]:
    """Run a one-shot container on the stack's network and return its exit code and output."""
    name = f"ahi-{plan.install_id}-probe-{suffix}"
    if not driver.image_present(image):
        driver.pull(image)
    driver.create_container(
        ContainerSpec(
            name=name,
            image=image,
            command=command,
            network=f"ahi-{plan.install_id}-net",
            labels=tuple(sorted(install_labels(plan.install_id).items())),
            restart="no",
        )
    )
    try:
        driver.start(name)
        code = driver.wait(name, timeout=60)
        return code, driver.logs(name)
    finally:
        driver.remove(name)


def stack_serves(driver: Driver, plan: Plan, attempts: int = 20) -> str:
    """Prove the stack is up: the web container answers and the store answers PING.

    Returns what the web container serves, which is the hub hostname it was built with. Real containers
    take a moment to start listening, so this retries; the fake answers first time.
    """
    last = ""
    for attempt in range(attempts):
        code, out = probe(driver, plan, PROBE_IMAGE, ("wget", "-qO-", "http://web/"), f"web{attempt}")
        if code == 0:
            break
        last = out
        time.sleep(1)
    else:
        raise AssertionError(f"web container never answered: {last}")
    for attempt in range(attempts):
        kv_code, kv_out = probe(driver, plan, KV_IMAGE, ("redis-cli", "-h", "kv", "ping"), f"kv{attempt}")
        if kv_code == 0 and "PONG" in kv_out:
            return out.strip()
        time.sleep(1)
    raise AssertionError(f"store never answered PING: {kv_out}")
