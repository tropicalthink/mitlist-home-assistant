"""A mitlist server of its own in Docker, and the people who live on it."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import subprocess
import time
from typing import Any

import requests

IMAGE = "ghcr.io/tropicalthink/mitlist:1.2.0"
POSTGRES = "postgres:16-alpine"
PREFIX = "mitha-e2e"
PORT = 18231
URL = f"http://127.0.0.1:{PORT}"

READ_SCOPES = [
    f"{domain}:read"
    for domain in (
        "groups",
        "lists",
        "chores",
        "calendar",
        "recipes",
        "pinwall",
        "notifications",
        "groceries",
        "activity",
        "attachments",
    )
]
WRITE_SCOPES = [
    f"{domain}:write"
    for domain in (
        "lists",
        "chores",
        "recipes",
        "pinwall",
        "notifications",
        "groceries",
        "attachments",
    )
]
MONEY_SCOPES = ["finance:read", "finance:write"]


def docker(*args: str, check: bool = True) -> str:
    """Run a docker command."""
    done = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    if check and done.returncode:
        raise RuntimeError(f"docker {args[0]}: {done.stderr.strip()}")
    return done.stdout.strip()


def remove() -> None:
    """Take away everything this test ever makes in Docker."""
    docker("rm", "-f", "-v", f"{PREFIX}-app", f"{PREFIX}-db", check=False)
    docker("network", "rm", PREFIX, check=False)


def wait_until_up(seconds: float = 90) -> None:
    """Wait for the server to answer."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if requests.get(f"{URL}/healthz", timeout=2).ok:
                return
        except requests.RequestException:
            pass
        time.sleep(0.5)
    said = subprocess.run(
        ["docker", "logs", "--tail", "40", f"{PREFIX}-app"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False,
    ).stdout  # fmt: skip
    raise RuntimeError(f"the server did not start: {said}")


@contextmanager
def running() -> Iterator[None]:
    """A server that starts empty and leaves nothing behind."""
    remove()
    try:
        docker("network", "create", PREFIX)
        docker(
            "run", "-d", "--name", f"{PREFIX}-db", "--network", PREFIX,
            "--memory", "256m", "--cpus", "1",
            "--tmpfs", "/var/lib/postgresql/data",
            "-e", "POSTGRES_USER=mitlist", "-e", "POSTGRES_PASSWORD=mitlist",
            "-e", "POSTGRES_DB=mitlist", POSTGRES,
        )  # fmt: skip
        environment = {
            "ENVIRONMENT": "production",
            "FRONTEND_URL": "http://mitlist.example.com",
            "PUBLIC_API_URL": "http://mitlist.example.com",
            "DATABASE_URL": f"postgres://mitlist:mitlist@{PREFIX}-db:5432/mitlist?sslmode=disable",
            "RUN_MIGRATIONS_ON_STARTUP": "true",
            "KEYS_PATH": "/app/data/keys",
            "STORAGE_LOCAL_PATH": "/app/data/uploads",
            "PASSWORD_AUTH_ENABLED": "true",
            "GUEST_AUTH_ENABLED": "true",
            "SIGNUP_MODE": "open",
        }
        docker(
            "run", "-d", "--name", f"{PREFIX}-app", "--network", PREFIX,
            "--memory", "384m", "--cpus", "1", "--restart", "on-failure",
            "-p", f"127.0.0.1:{PORT}:80",
            *(part for name, value in environment.items() for part in ("-e", f"{name}={value}")),
            IMAGE,
        )  # fmt: skip
        wait_until_up()
        yield
    finally:
        remove()


def stop() -> None:
    """The server goes away."""
    docker("stop", "-t", "2", f"{PREFIX}-app")


def start() -> None:
    """The server comes back."""
    docker("start", f"{PREFIX}-app")
    wait_until_up()


class ApiError(Exception):
    """The server refused something."""

    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"{status}: {body}")
        self.status = status


class Person:
    """Somebody with the mitlist app: what they do goes through the app's API."""

    def __init__(self, first_name: str, last_name: str = "") -> None:
        """Sign up."""
        self.token = ""
        session = self.post(
            "/auth/register",
            {
                "email": f"{first_name.lower()}.{time.time_ns()}@example.com",
                "password": "Long-enough-pw-1",
                "first_name": first_name,
                "last_name": last_name,
            },
        )
        self.token = session["access_token"]
        self.id: str = session["user"]["id"]
        self.name = first_name

    def call(self, method: str, path: str, body: Any = None, **params: str) -> Any:
        """One request to the server."""
        answer = requests.request(
            method,
            f"{URL}/api/v1{path}",
            json=body,
            params=params,
            headers={"Authorization": f"Bearer {self.token}"} if self.token else {},
            timeout=20,
        )
        if not answer.ok:
            raise ApiError(answer.status_code, answer.text)
        return answer.json() if answer.content else None

    def get(self, path: str, **params: str) -> Any:
        """Read something."""
        return self.call("GET", path, **params)

    def post(self, path: str, body: Any = None, **params: str) -> Any:
        """Make something."""
        return self.call("POST", path, body if body is not None else {}, **params)

    def household(self, name: str, time_zone: str, currency: str = "EUR") -> str:
        """Move into a new household."""
        made: str = self.post("/groups", {"name": name})["id"]
        self.call("PATCH", f"/groups/{made}", {"time_zone": time_zone, "currency": currency})
        return made

    def join(self, inviter: Person, household: str) -> None:
        """Move in with somebody."""
        self.post("/groups/join", {"code": inviter.post(f"/groups/{household}/members")["code"]})

    def connection(self, households: list[str], scopes: list[str]) -> tuple[str, str]:
        """A connection made under You > Connections: its token and its id."""
        made = self.post(
            "/auth/integration-credentials",
            {"name": "Home Assistant", "group_ids": households, "scopes": scopes},
        )
        return made["token"], made.get("id") or made["credential"]["id"]
