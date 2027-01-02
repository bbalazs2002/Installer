"""A stand-in for ``docker exec installer-auth node bin/admin.js ...``: the same JSON protocol,
with the accounts and clients kept in memory."""

from __future__ import annotations

import json
from typing import Any

from testsupport.fake_docker import ExecRecord

from installer.docker import ExecResult


def _opts(argv: list[str]) -> tuple[list[str], dict[str, Any]]:
    words: list[str] = []
    options: dict[str, Any] = {}
    flags = {"admin", "password", "totp", "new-secret", "stdin", "check", "show", "reset"}
    i = 0
    while i < len(argv):
        word = argv[i]
        if not word.startswith("--"):
            words.append(word)
        elif word[2:] in flags:
            options[word[2:]] = True
        elif word in {"--redirect", "--logout-redirect"}:
            i += 1
            options.setdefault(word[2:], []).append(argv[i])
        else:
            i += 1
            options[word[2:]] = argv[i]
        i += 1
    return words, options


class FakeAuthService:
    def __init__(self) -> None:
        self.users: dict[str, dict[str, Any]] = {}
        self.clients: dict[str, dict[str, Any]] = {}
        self.calls: list[list[str]] = []
        self.down = False  # nothing answers
        self.counter = 0
        self.rotated = 0
        self.brands: dict[str, dict[str, Any]] = {}
        self.brand_files: dict[str, dict[str, str]] = {}
        self.stdin_seen: list[dict[str, Any]] = []
        self.invites: list[dict[str, Any]] = []

    def __call__(self, record: ExecRecord) -> ExecResult | None:
        if record.args[:2] != ("node", "bin/admin.js"):
            return None
        if self.down:
            return ExecResult(1, b"", b"Error: no such container")
        argv = list(record.args[2:])
        self.calls.append(argv)
        words, o = _opts(argv)
        key = " ".join(words)
        try:
            stdin = json.loads(record.stdin) if record.stdin else None
            if stdin is not None:
                self.stdin_seen.append(stdin)
            data = self.handle(key, o, stdin)
        except KeyError as exc:
            data = {"ok": False, "error": f"no such thing: {exc}", "code": "missing"}
        return ExecResult(0 if data["ok"] else 1, (json.dumps(data) + "\n").encode())

    def secret(self) -> str:
        self.counter += 1
        return f"secret-{self.counter}"

    def handle(
        self, key: str, o: dict[str, Any], stdin: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if key == "status":
            return {
                "ok": True, "version": "1.0.0", "users": len(self.users), "admins": 0,
                "locked": 0, "clients": len(self.clients), "deviceSessions": 0,
                "suspiciousSessions": 0,
            }  # fmt: skip
        if key == "user add":
            self.users[o["email"]] = {
                "email": o["email"],
                "name": o["name"],
                "admin": bool(o.get("admin")),
                "app": o.get("app"),
            }
            return {
                "ok": True,
                "user": {"id": "u1", "email": o["email"]},
                "access": "granted" if o.get("app") == "listed-app" else None,
                "link": f"https://auth.example.com/setup/{o['email']}",
                "expiresAt": "2027-01-04T00:00:00Z",
            }
        if key in {"invite add", "invite renew"}:
            self.invites.append({"client": o["client"], "email": o["email"], "name": o.get("name")})
            if o["email"] in self.users and key == "invite add":
                return {"ok": True, "already": True}
            return {
                "ok": True,
                "already": False,
                "link": f"https://auth.example.com/invite/{o['email']}",
                "expiresAt": "2027-01-04T00:00:00Z",
            }
        if key == "invite revoke":
            return {"ok": True}
        if key == "invite list":
            rows = [
                {**i, "status": "pending", "expiresAt": "2027-01-04T00:00:00Z"}
                for i in self.invites
                if not o.get("client") or i["client"] == o["client"]
            ]
            return {"ok": True, "invitations": rows}
        if key == "user list":
            rows = [
                {**u, "disabled": False, "locked": False, "ready": True}
                for u in self.users.values()
            ]
            return {"ok": True, "users": rows}
        if key == "user delete":
            self.users.pop(o["email"])
            return {"ok": True}
        if key.startswith("user "):
            return {
                "ok": True,
                "link": "https://auth.example.com/setup/x",
                "expiresAt": "soon",
                "user": {},
            }
        if key == "client upsert":
            known = self.clients.get(o["id"])
            secret = (
                self.secret()
                if (known is None or known["disabled"] or o.get("new-secret"))
                else None
            )
            self.clients[o["id"]] = {
                "display": o["display"],
                "redirect": o["redirect"],
                "access": o["access"],
                "source": o["source"],
                "disabled": False,
                "logout": o.get("logout-redirect", (known or {}).get("logout", [])),
            }
            return {"ok": True, "id": o["id"], "secret": secret, "created": known is None}
        if key == "client add":
            self.clients[o["id"]] = {
                "display": o["display"],
                "redirect": o["redirect"],
                "access": o.get("access", "all"),
                "source": "external",
                "disabled": False,
                "logout": o.get("logout-redirect", []),
            }
            return {"ok": True, "id": o["id"], "secret": self.secret()}
        if key == "client logout-set":
            self.clients[o["id"]]["logout"] = o.get("logout-redirect", [])
            return {"ok": True, "logoutRedirects": self.clients[o["id"]]["logout"]}
        if key == "client brand-set":
            assert stdin is not None
            _ = self.clients[o["id"]]
            if stdin.get("replaceFiles"):
                self.brand_files[o["id"]] = {}
            self.brand_files.setdefault(o["id"], {}).update(stdin.get("files", {}))
            self.brands.setdefault(o["id"], {}).update(stdin.get("meta", {}))
            files = [{"path": p, "bytes": len(c)} for p, c in self.brand_files[o["id"]].items()]
            return {
                "ok": True,
                "brand": {**self.brands[o["id"]], "version": "0123456789ab", "files": files},
            }
        if key == "client brand-show":
            files = [{"path": p} for p in self.brand_files.get(o["id"], {})]
            return {"ok": True, "brand": {**self.brands.get(o["id"], {}), "files": files}}
        if key == "client brand-reset":
            self.brands.pop(o["id"], None)
            self.brand_files.pop(o["id"], None)
            return {"ok": True}
        if key == "client brand-check":
            assert stdin is not None
            return {"ok": True, "files": len(stdin.get("files", {})), "bytes": 1}
        if key == "client rotate":
            _ = self.clients[o["id"]]
            return {"ok": True, "id": o["id"], "secret": self.secret()}
        if key == "client disable":
            self.clients[o["id"]]["disabled"] = True
            return {"ok": True}
        if key == "client remove":
            del self.clients[o["id"]]
            return {"ok": True}
        if key == "client list":
            rows = [
                {
                    "id": k,
                    "display": v["display"],
                    "redirects": v["redirect"],
                    "access": v["access"],
                    "source": v["source"],
                    "disabled": v["disabled"],
                }
                for k, v in self.clients.items()
            ]
            return {"ok": True, "clients": rows}
        if key == "rotate-key":
            self.rotated += 1
            return {"ok": True, "updated": 2, "total": 2}
        if key.startswith("access "):
            return {"ok": True}
        return {"ok": False, "error": f"Unknown command: {key}", "code": "usage"}
