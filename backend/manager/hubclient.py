"""The installer's client for the hub's public APIs (invariant 4: the open hub holds the API, the closed
installer drives it from outside).

- ``/healthz`` (V1-HUB-05): database and migrations, so apply can wait for a ready hub.
- ``/api/setup/v1`` (V1-HUB-03): first team, farm, crafts and an API key, once.
- ``/api/crafts/v1`` (V2-CRAFT-02): the crafts the hub shows tools for, turned on when the plan adds one.
- ``/api/connections/{kind}``: registering connected services, such as Spoolman (V1-SPOOL-04).
- ``/api/platform/shares``: the shared folders the hub keeps, read when a person's desktop starts
  (OrcaSlicer storage, step 3).

The API key and setup token are sent as headers and never appear in an error detail.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from manager.errors import InstallerError


@dataclass(frozen=True)
class SetupStatus:
    complete: bool
    farm: str | None


@dataclass(frozen=True)
class SetupResult:
    api_key: str
    team_name: str
    farm: str


def _default_client() -> httpx.Client:
    return httpx.Client(timeout=15, follow_redirects=False)


class HubClient:
    def __init__(self, base_url: str, http: Callable[[], httpx.Client] = _default_client) -> None:
        self.base_url = base_url.rstrip("/")
        self._http = http

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            with self._http() as client:
                return client.request(method, f"{self.base_url}{path}", **kwargs)
        except httpx.HTTPError as exc:
            raise InstallerError("HUB_UNREACHABLE", f"{method} {path}: {type(exc).__name__}") from None

    @staticmethod
    def _json(response: httpx.Response, path: str) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise InstallerError("HUB_BAD_RESPONSE", f"{path} answered {response.status_code} without JSON")
        return body

    def health(self) -> dict[str, Any]:
        """The hub's health. Raises HUB_NOT_READY until the database is up and migrations are done."""
        response = self._request("GET", "/healthz")
        body = self._json(response, "/healthz") if response.content else {}
        if response.status_code != 200 or body.get("migrations") != "done":
            raise InstallerError(
                "HUB_NOT_READY",
                f"/healthz answered {response.status_code}, database {body.get('database')}, "
                f"migrations {body.get('migrations')}",
            )
        return body

    def setup_status(self) -> SetupStatus:
        response = self._request("GET", "/api/setup/v1/status")
        body = self._json(response, "/api/setup/v1/status")
        if response.status_code != 200 or body.get("api_version") != 1:
            raise InstallerError("HUB_BAD_RESPONSE", f"setup status answered {response.status_code}")
        return SetupStatus(complete=bool(body.get("setup_complete")), farm=body.get("farm"))

    def initialize(
        self, token: str, farm: str, team_name: str, crafts: list[str] | None = None
    ) -> SetupResult:
        body: dict[str, Any] = {"farm": farm, "team_name": team_name, "key_name": "OpenPrintHQ installer"}
        if crafts:
            body["crafts"] = list(crafts)  # the optional crafts (V2-CRAFT-02); 3D printing always is
        response = self._request(
            "POST",
            "/api/setup/v1/initialize",
            headers={"Authorization": f"Bearer {token}"},
            json=body,
        )
        if response.status_code == 401:
            raise InstallerError("HUB_SETUP_TOKEN_REFUSED")
        if response.status_code == 409:
            raise InstallerError("HUB_SETUP_ALREADY_DONE")
        body = self._json(response, "/api/setup/v1/initialize")
        if response.status_code != 200 or not isinstance(body.get("api_key"), str):
            raise InstallerError(
                "HUB_BAD_RESPONSE", f"setup answered {response.status_code}: {body.get('detail')}"
            )
        team = body.get("team") or {}
        return SetupResult(
            api_key=body["api_key"], team_name=str(team.get("name", "")), farm=str(body.get("farm"))
        )

    def set_connection(
        self, api_key: str, kind: str, config: dict[str, Any], secrets: dict[str, str] | None = None
    ) -> None:
        body: dict[str, Any] = {"config": config}
        if secrets:
            # Kept by the hub as the connection's secrets, never shown back.
            body["secrets"] = secrets
        response = self._request(
            "PUT",
            f"/api/connections/{kind}",
            headers={"Authorization": f"Bearer {api_key}"},
            json=body,
        )
        if response.status_code == 400:
            detail = self._json(response, kind).get("detail")
            raise InstallerError("HUB_CONNECTION_REFUSED", f"{kind}: {detail}")
        if response.status_code != 200:
            raise InstallerError("HUB_BAD_RESPONSE", f"connection {kind} answered {response.status_code}")

    def crafts(self, api_key: str) -> list[str]:
        """The crafts the hub has on, 3d_printing among them (V2-CRAFT-02)."""
        response = self._request("GET", "/api/crafts/v1", headers={"Authorization": f"Bearer {api_key}"})
        body = self._json(response, "/api/crafts/v1")
        if response.status_code != 200 or not isinstance(body.get("enabled"), list):
            raise InstallerError("HUB_BAD_RESPONSE", f"/api/crafts/v1 answered {response.status_code}")
        return [str(c) for c in body["enabled"]]

    def set_apps(self, api_key: str, apps: list[dict[str, Any]]) -> list[str]:
        """Tells the hub the desktop apps this installation runs (V2-APPS-05): each is put in its craft's
        sidebar group and given per person on People. Answers the ids the hub now has."""
        response = self._request(
            "PUT", "/api/apps/v1", headers={"Authorization": f"Bearer {api_key}"}, json={"apps": list(apps)}
        )
        body = self._json(response, "/api/apps/v1")
        if response.status_code != 200 or not isinstance(body.get("apps"), list):
            why = f"apps answered {response.status_code}: {body.get('detail')}"
            raise InstallerError("HUB_BAD_RESPONSE", why)
        return [str(a.get("id")) for a in body["apps"]]

    def desktop_files(self, api_key: str) -> str | None:
        """The hub's choice for the desktops' files (V2-APPS-09), or None when it has none yet. A hub from
        before the setting answers 404, read as none."""
        response = self._request("GET", "/api/apps/v1/files", headers={"Authorization": f"Bearer {api_key}"})
        if response.status_code == 404:
            return None
        body = self._json(response, "/api/apps/v1/files")
        if response.status_code != 200 or "files" not in body:
            raise InstallerError("HUB_BAD_RESPONSE", f"/api/apps/v1/files answered {response.status_code}")
        value = body["files"]
        return str(value) if value else None

    def set_desktop_files(self, api_key: str, files: str) -> None:
        """Tells the hub the choice for the desktops' files (V2-APPS-09)."""
        response = self._request(
            "PUT", "/api/apps/v1/files", headers={"Authorization": f"Bearer {api_key}"}, json={"files": files}
        )
        body = self._json(response, "/api/apps/v1/files")
        if response.status_code != 200:
            why = f"files answered {response.status_code}: {body.get('detail')}"
            raise InstallerError("HUB_BAD_RESPONSE", why)

    def set_crafts(self, api_key: str, crafts: list[str]) -> list[str]:
        """Turns the optional crafts listed on and the others off; answers the crafts now on (V2-CRAFT-02)."""
        response = self._request(
            "PUT",
            "/api/crafts/v1",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"enabled": list(crafts)},
        )
        body = self._json(response, "/api/crafts/v1")
        if response.status_code != 200 or not isinstance(body.get("enabled"), list):
            raise InstallerError(
                "HUB_BAD_RESPONSE", f"crafts answered {response.status_code}: {body.get('detail')}"
            )
        return [str(c) for c in body["enabled"]]

    def make_key(self, api_key: str, name: str, scopes: list[str]) -> str:
        """A new hub API key, for a companion such as the store's connector. Shown by the hub once."""
        response = self._request(
            "POST",
            "/api/keys",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"name": name, "scopes": scopes},
        )
        body = self._json(response, "/api/keys")
        if response.status_code != 200 or not body.get("key"):
            raise InstallerError("HUB_BAD_RESPONSE", f"/api/keys answered {response.status_code}")
        return str(body["key"])

    def mobile_key(self, api_key: str, name: str, scopes: list[str], bind_instance: bool) -> dict[str, Any]:
        """A key for a companion app, made with the hub's app-key API: no expiry, optionally bound to the
        first install of the app that uses it. ``{"key": ..., "id": ...}``; the hub shows the key once."""
        response = self._request(
            "POST",
            "/api/mobile/v1/keys",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"name": name, "scopes": scopes, "expires_in_days": None, "bind_instance": bind_instance},
        )
        body = self._json(response, "/api/mobile/v1/keys")
        if response.status_code != 200 or not body.get("key"):
            raise InstallerError("HUB_BAD_RESPONSE", f"/api/mobile/v1/keys answered {response.status_code}")
        return {"key": str(body["key"]), "id": body.get("id")}

    def password_link(self, api_key: str, email: str) -> dict[str, Any]:
        """A one-time link to the hub's page where the person with this login chooses its password (round 29):
        ``{"link": ..., "expires_in_minutes": ..., "user": ...}``. Only the key setup minted may ask."""
        response = self._request(
            "POST",
            "/api/setup/v1/password-link",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"email": email},
        )
        body = self._json(response, "/api/setup/v1/password-link")
        if response.status_code == 404:
            raise InstallerError("AUTH_LINK_NOT_YET", "the owner's login is not in the directory yet")
        if response.status_code != 200 or not body.get("link"):
            raise InstallerError(
                "HUB_BAD_RESPONSE", f"/api/setup/v1/password-link answered {response.status_code}"
            )
        return body

    def update_notice(
        self, api_key: str, part: str, version: str, title: str, message: str, ready: bool
    ) -> None:
        """Tell the hub a new version of a part waits on the installer's update page, or that it is installed
        (V2-ORCA-17): an alert in its inbox while it waits. Only the key setup minted may."""
        path = "/api/setup/v1/updates"
        response = self._request(
            "POST",
            path,
            headers={"Authorization": f"Bearer {api_key}"},
            json={"part": part, "version": version, "title": title, "message": message, "ready": ready},
        )
        if response.status_code != 200:
            raise InstallerError("HUB_BAD_RESPONSE", f"{path} answered {response.status_code}")

    def backup_notice(self, api_key: str, ok: bool, title: str, message: str) -> None:
        """Tell the hub a backup failed, for an alert to its owner, or that backups work again, which closes
        it (V1-BACK-11). A hub without the call yet has nowhere to show it."""
        path = "/api/setup/v1/backups"
        response = self._request(
            "POST",
            path,
            headers={"Authorization": f"Bearer {api_key}"},
            json={"ok": ok, "title": title, "message": message},
        )
        if response.status_code not in (200, 404, 405):
            raise InstallerError("HUB_BAD_RESPONSE", f"{path} answered {response.status_code}")

    def release(self, api_key: str) -> dict[str, Any] | None:
        """The owner's answers in Settings, Updates (V2-TRAIN-02): the train, whether updates are installed
        automatically, the time zone, and a request not yet done. None from a hub without them."""
        path = "/api/setup/v1/release"
        response = self._request("GET", path, headers={"Authorization": f"Bearer {api_key}"})
        if response.status_code == 404:
            return None
        body = self._json(response, path)
        if response.status_code != 200 or not isinstance(body.get("automatic"), bool):
            raise InstallerError("HUB_BAD_RESPONSE", f"{path} answered {response.status_code}")
        return body

    def report_release(self, api_key: str, status: dict[str, Any], request_done: str | None = None) -> bool:
        """Tells the hub how updates stand, for that page. False from a hub without it."""
        path = "/api/setup/v1/release"
        response = self._request(
            "PUT",
            path,
            headers={"Authorization": f"Bearer {api_key}"},
            json={"status": status, "request_done": request_done},
        )
        if response.status_code in (404, 405):
            return False
        if response.status_code != 200:
            raise InstallerError("HUB_BAD_RESPONSE", f"{path} answered {response.status_code}")
        return True

    def keys(self, api_key: str) -> list[dict[str, Any]]:
        """The team's keys, with their scopes, whether revoked, and when first and last used."""
        response = self._request("GET", "/api/mobile/v1/keys", headers={"Authorization": f"Bearer {api_key}"})
        body = self._json(response, "/api/mobile/v1/keys")
        if response.status_code != 200:
            raise InstallerError("HUB_BAD_RESPONSE", f"/api/mobile/v1/keys answered {response.status_code}")
        return list(body.get("keys") or [])

    def revoke_key(self, api_key: str, key_id: str) -> None:
        response = self._request(
            "DELETE", f"/api/mobile/v1/keys/{key_id}", headers={"Authorization": f"Bearer {api_key}"}
        )
        if response.status_code not in (200, 404):
            raise InstallerError(
                "HUB_BAD_RESPONSE", f"DELETE /api/mobile/v1/keys answered {response.status_code}"
            )

    def test_connection(self, api_key: str, kind: str) -> tuple[bool, str]:
        response = self._request(
            "POST", f"/api/connections/{kind}/test", headers={"Authorization": f"Bearer {api_key}"}
        )
        body = self._json(response, f"connection {kind} test")
        if response.status_code != 200:
            raise InstallerError(
                "HUB_BAD_RESPONSE", f"connection {kind} test answered {response.status_code}"
            )
        return bool(body.get("last_test_ok")), str(body.get("last_test_msg") or "")

    # Reachability checks (the hub's /api/setup/v1/reach, V1-PROXY-02 and V1-PROXY-07)

    def reach_new(self, api_key: str) -> dict[str, str]:
        response = self._request(
            "POST", "/api/setup/v1/reach", headers={"Authorization": f"Bearer {api_key}"}
        )
        body = self._json(response, "/api/setup/v1/reach")
        if response.status_code != 200 or not isinstance(body.get("token"), str):
            raise InstallerError("HUB_BAD_RESPONSE", f"reach check answered {response.status_code}")
        return {"token": body["token"], "path": str(body["path"]), "expires_at": str(body["expires_at"])}

    def reach_status(self, api_key: str, token: str) -> dict[str, Any]:
        response = self._request(
            "GET", f"/api/setup/v1/reach/{token}/status", headers={"Authorization": f"Bearer {api_key}"}
        )
        if response.status_code == 404:
            return {"seen": False, "expired": True, "via_proxy": None}
        body = self._json(response, "reach status")
        if response.status_code != 200:
            raise InstallerError("HUB_BAD_RESPONSE", f"reach status answered {response.status_code}")
        return {"seen": bool(body.get("seen")), "expired": False, "via_proxy": body.get("via_proxy")}

    def team_members(self, api_key: str) -> list[dict[str, Any]]:
        """The people in the installer's team, with their roles (V1-AUTH-02)."""
        response = self._request("GET", "/api/team", headers={"Authorization": f"Bearer {api_key}"})
        body = self._json(response, "/api/team")
        if response.status_code != 200:
            raise InstallerError("HUB_BAD_RESPONSE", f"team answered {response.status_code}")
        return [m for m in body.get("members", []) if isinstance(m, dict)]

    def shares(self, api_key: str) -> list[dict[str, Any]]:
        """The hub's shared folders (step 3): ``{"shares": [{"slug", "name", "read_group", "write_group",
        "deleting"}]}``. An older hub without them answers 404: no shares. Entries without a slug are left
        out."""
        response = self._request(
            "GET", "/api/platform/shares", headers={"Authorization": f"Bearer {api_key}"}
        )
        if response.status_code == 404:
            return []
        if response.status_code != 200:
            raise InstallerError("HUB_BAD_RESPONSE", f"/api/platform/shares answered {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise InstallerError("HUB_BAD_RESPONSE", "/api/platform/shares answered without JSON") from None
        if isinstance(body, dict):
            body = body.get("shares")
        if not isinstance(body, list):
            raise InstallerError("HUB_BAD_RESPONSE", "/api/platform/shares answered without a list")
        return [s for s in body if isinstance(s, dict) and isinstance(s.get("slug"), str) and s["slug"]]

    def forget_share(self, api_key: str, slug: str) -> None:
        """Tell the hub a shared folder's files are gone, so it forgets the folder and its groups
        (V2-ORCA-12). One it no longer has is forgotten already."""
        response = self._request(
            "DELETE", f"/api/platform/shares/{slug}", headers={"Authorization": f"Bearer {api_key}"}
        )
        if response.status_code not in (200, 404):
            raise InstallerError(
                "HUB_BAD_RESPONSE", f"forgetting a shared folder answered {response.status_code}"
            )
