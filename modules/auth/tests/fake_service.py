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
    flags = {"admin", "password", "totp", "new-secret"}
    i = 0
    while i < len(argv):
        word = argv[i]
        if not word.startswith("--"):
            words.append(word)
        elif word[2:] in flags:
            options[word[2:]] = True
        elif word == "--redirect":
            i += 1
            options.setdefault("redirect", []).append(argv[i])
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
            data = self.handle(key, o)
        except KeyError as exc:
            data = {"ok": False, "error": f"no such thing: {exc}", "code": "missing"}
        return ExecResult(0 if data["ok"] else 1, (json.dumps(data) + "\n").encode())

    def secret(self) -> str:
        self.counter += 1
        return f"secret-{self.counter}"

    def handle(self, key: str, o: dict[str, Any]) -> dict[str, Any]:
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
            }
            return {
                "ok": True,
                "user": {"id": "u1", "email": o["email"]},
                "link": f"https://auth.example.com/setup/{o['email']}",
                "expiresAt": "2027-01-04T00:00:00Z",
            }
        if key == "user list":
            rows = [
                {**u, "disabled": False, "locked": False, "ready": True}
                for u in self.users.values()
            ]
            return {"ok": True, "users": rows}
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
            }
            return {"ok": True, "id": o["id"], "secret": secret, "created": known is None}
        if key == "client add":
            self.clients[o["id"]] = {
                "display": o["display"],
                "redirect": o["redirect"],
                "access": o.get("access", "all"),
                "source": "external",
                "disabled": False,
            }
            return {"ok": True, "id": o["id"], "secret": self.secret()}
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
