"""Put up a test copy that stays, with short limits. Run inside the installer's dev image, from backend/."""
import json, os, socket, ssl, sys, time
sys.path.insert(0, "/repo/backend")
from pathlib import Path
from manager import authelia, components as comp, license as lic
from manager.config import Settings
from manager.driver import real_driver
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.main import create_app
from tests.support.api import signed_in
from tests.support.records import attach
from tests.support.signin import choose_password, create_person
from tests.support.v1 import LOGIN, with_login
from manager.apply.runner import directory_client
authelia.SESSION_IDLE, authelia.SESSION_TOTAL = os.environ.get("IDLE", "75s"), os.environ.get("TOTAL", "10m")
ID = "e2e-signin-keep"
driver = real_driver(any_host_port=True)
data = Path("/keep"); fresh = not (data / "state.json").exists() and not any(data.iterdir())
installer = Installer(Settings(bind="127.0.0.1", port=18367, data_dir=data, self_container=socket.gethostname(), resume_apply=False),
    driver_factory=lambda: driver, name_taken=lambda n: False, apply_overrides={"wait_seconds": 420})
attach(installer)
if fresh:
    st = installer.load(); st.install_id = ID; installer.save(st)
    installer.accept_license(lic.LICENSE_VERSION, "test")
with_login(installer)
if fresh:
    installer.preflight(None); installer.answer_access(False, f"hub.{ID}.example.test", "Test workshop"); installer.continue_preflight()
    need = ComponentChoice(choice="need")
    installer.answer_components({"database": need, "spoolman": need, "proxy": need, "openprinthq": need,
        "orcaslicer": ComponentChoice(choice="need", orcaslicer_desktops="shared")}, ["laser"])
if not fresh and os.environ.get("ROTATE"):
    sec = installer.store.load_secrets(); sec.discard(comp.ROTATED); installer.store.save_secrets(sec)
view = installer.start_apply(background=False) if fresh else installer.apply_update(background=False)
print(view["apply"]["state"], json.dumps(view["apply"].get("error")))
plan = installer.load().plan
hub = f"https://{plan.hostnames['hub']}"
if fresh:
    ctx = ssl.create_default_context(cadata=installer.ca_certificate())
    api = signed_in(create_app(installer.settings, installer))
    choose_password(api.post("/api/v1/install/auth/password-link").json()["link"], "Owner-chooses-this-9!", ctx)
    d = directory_client(installer.store.load_secrets()); create_person(d, "maker", "Maker-chooses-this-4!", (authelia.USER_GROUP,)); d.close()
print(hub, LOGIN["username"])
