"""LLDAP's API, as the manager uses it to set up the logins and groups (round 29).

People and groups go through LLDAP's GraphQL API, as its administrator; passwords of the service accounts
(the hub's and Authelia's) through LDAP's password modify operation. The owner's login is made without a
password: the owner chooses it on the hub's one-time page. Every call changes only what is not already right.
"""

from collections.abc import Callable
from typing import Any

import httpx

from manager.errors import InstallerError


def _default_http() -> httpx.Client:
    return httpx.Client(timeout=15, follow_redirects=False)


class Lldap:
    def __init__(
        self,
        url: str,
        ldap_url: str,
        base_dn: str,
        admin: str,
        password: str,
        http: Callable[[], httpx.Client] = _default_http,
    ) -> None:
        self.url = url.rstrip("/")
        self.ldap_url = ldap_url
        self.base_dn = base_dn
        self.admin = admin
        self.password = password
        self.http = http
        self._token: str | None = None

    def close(self) -> None:
        pass

    def __enter__(self) -> "Lldap":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _post(self, path: str, body: dict[str, Any], token: str | None = None) -> httpx.Response:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            with self.http() as client:
                return client.post(f"{self.url}{path}", json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise InstallerError("AUTH_DIRECTORY_UNREACHABLE", f"{path}: {type(exc).__name__}") from None

    def ready(self) -> None:
        self._token = None
        self._login()

    def _login(self) -> str:
        if self._token:
            return self._token
        r = self._post("/auth/simple/login", {"username": self.admin, "password": self.password})
        if r.status_code != 200:
            raise InstallerError("AUTH_DIRECTORY_REFUSED", f"sign-in answered {r.status_code}")
        self._token = str(r.json()["token"])
        return self._token

    def gql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        r = self._post("/api/graphql", {"query": query, "variables": variables or {}}, token=self._login())
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200 or body.get("errors"):
            message = "; ".join(e.get("message", "") for e in body.get("errors") or []) or str(r.status_code)
            raise InstallerError("AUTH_DIRECTORY_REFUSED", message[:300])
        return body.get("data") or {}

    # Groups and users

    def groups(self) -> dict[str, int]:
        rows = self.gql("{ groups { id displayName } }").get("groups") or []
        return {g["displayName"]: int(g["id"]) for g in rows}

    def ensure_group(self, name: str) -> tuple[int, bool]:
        found = self.groups().get(name)
        if found is not None:
            return found, False
        made = self.gql("mutation($n: String!) { createGroup(name: $n) { id } }", {"n": name})
        return int(made["createGroup"]["id"]), True

    def user(self, uid: str) -> dict[str, Any] | None:
        rows = self.gql("{ users { id email displayName groups { displayName } } }").get("users") or []
        return next((u for u in rows if u["id"] == uid), None)

    def people(self) -> dict[str, str]:
        """Every login, with its display name: the people whose desktops the owner sees (V2-ORCA-10)."""
        rows = self.gql("{ users { id displayName } }").get("users") or []
        return {r["id"]: r.get("displayName") or r["id"] for r in rows}

    def ensure_user(self, uid: str, email: str, name: str) -> bool:
        found = self.user(uid)
        if found is None:
            self.gql(
                "mutation($u: CreateUserInput!) { createUser(user: $u) { id } }",
                {"u": {"id": uid, "email": email, "displayName": name}},
            )
            return True
        if found.get("email") != email:
            self.gql(
                "mutation($u: UpdateUserInput!) { updateUser(user: $u) { ok } }",
                {"u": {"id": uid, "email": email}},
            )
            return True
        return False

    def ensure_member(self, uid: str, group: str) -> bool:
        found = self.user(uid) or {}
        if group in {g["displayName"] for g in found.get("groups") or []}:
            return False
        group_id, _ = self.ensure_group(group)
        self.gql(
            "mutation($u: String!, $g: Int!) { addUserToGroup(userId: $u, groupId: $g) { ok } }",
            {"u": uid, "g": group_id},
        )
        return True

    # Passwords

    def can_bind(self, uid: str, password: str) -> bool:
        from ldap3 import Connection, Server
        from ldap3.core.exceptions import LDAPException

        try:
            conn = Connection(
                Server(self.ldap_url, connect_timeout=10), self._dn(uid), password, receive_timeout=15
            )
            ok = bool(conn.bind())
            conn.unbind()
            return ok
        except LDAPException:
            return False

    def set_password(self, uid: str, password: str) -> None:
        from ldap3 import Connection, Server
        from ldap3.core.exceptions import LDAPException

        try:
            conn = Connection(
                Server(self.ldap_url, connect_timeout=10),
                self._dn(self.admin),
                self.password,
                auto_bind=True,
                receive_timeout=15,
            )
            try:
                ok = conn.extend.standard.modify_password(self._dn(uid), None, password)
            finally:
                conn.unbind()
        except LDAPException as exc:
            raise InstallerError(
                "AUTH_DIRECTORY_REFUSED", f"password for {uid}: {type(exc).__name__}"
            ) from None
        if not ok:
            raise InstallerError("AUTH_DIRECTORY_REFUSED", f"password for {uid} not taken")

    def ensure_password(self, uid: str, password: str) -> bool:
        if self.can_bind(uid, password):
            return False
        self.set_password(uid, password)
        return True

    def _dn(self, uid: str) -> str:
        return f"uid={uid},ou=people,{self.base_dn}"
