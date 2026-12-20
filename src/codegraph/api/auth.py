"""Who is calling (Stage 10.5, D3 as refined in 10.1).

Callers send ``Authorization: Bearer <key>``. The service stores only each key's SHA-256
(``APP_API_KEYS``) and compares digests in constant time against every entry, so neither the
key nor which entry nearly matched leaks through timing. A ``ui`` key may also send
``X-End-User`` (an opaque id of its visitor), which the rate limit then counts apart;
``metrics`` keys may only read ``/metrics``.

``APP_AUTH=off`` makes every caller ``anonymous``; the app refuses to start that way unless
``APP_HOST`` is a loopback address.
"""

import hashlib
import hmac
import ipaddress
import re
import secrets
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from codegraph.api.errors import ProblemError
from codegraph.config import Settings
from codegraph.config.settings import ApiKeyEntry
from codegraph.target import ServeConfigError

ANONYMOUS = "anonymous"
_END_USER = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

bearer = HTTPBearer(auto_error=False, description="An API key (`codegraph serve key`).")


@dataclass(frozen=True)
class Caller:
    key_id: str
    kind: str  # client, ui or metrics
    end_user: str | None = None

    @property
    def limit_key(self) -> str:
        """Whom the rate limit counts: the key, or the key's end user for a ui key."""
        return f"{self.key_id}/{self.end_user}" if self.end_user else self.key_id

    @property
    def owner(self) -> str:
        """Who owns conversations and traces: the key, or the key's end user for a ui key, so
        one visitor of the UI cannot reach another's even with its id (10.14)."""
        return self.limit_key


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def new_key() -> str:
    return "cgk_" + secrets.token_urlsafe(32)


def is_loopback(host: str) -> bool:
    if host in ("localhost", "localhost.localdomain"):
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def check_auth_settings(settings: Settings) -> None:
    """Refuse a configuration that would expose the API without keys, or lock everyone out."""
    if settings.app_auth == "off":
        if not is_loopback(settings.app_host):
            raise ServeConfigError(
                f"APP_AUTH=off with APP_HOST={settings.app_host}: without keys the API may "
                "only listen on a loopback address"
            )
        return
    if not any(k.kind in ("client", "ui") for k in settings.app_api_keys):
        raise ServeConfigError(
            "APP_AUTH is on but APP_API_KEYS has no client or ui key: make one with "
            "'codegraph serve key'"
        )
    ids = [k.id for k in settings.app_api_keys]
    if len(set(ids)) != len(ids):
        raise ServeConfigError("APP_API_KEYS has two keys with the same id")


def find_key(entries: list[ApiKeyEntry], key: str) -> ApiKeyEntry | None:
    digest = hash_key(key)
    found = None
    for entry in entries:  # every entry, so the time does not depend on which matched
        if hmac.compare_digest(digest, entry.sha256):
            found = entry
    return found


def authenticate(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Caller:
    settings: Settings = request.app.state.ctx.settings
    if settings.app_auth == "off":
        caller = Caller(key_id=ANONYMOUS, kind="client")
    else:
        if credentials is None or not credentials.credentials:
            raise ProblemError("unauthorized", "send an API key as 'Authorization: Bearer <key>'")
        entry = find_key(settings.app_api_keys, credentials.credentials)
        if entry is None:
            raise ProblemError("unauthorized", "the API key is not valid")
        end_user = None
        if entry.kind == "ui":
            given = request.headers.get("x-end-user")
            if given is not None:
                if not _END_USER.match(given):
                    raise ProblemError("invalid-request", "X-End-User: 1 to 64 of [A-Za-z0-9._-]")
                end_user = given
        caller = Caller(key_id=entry.id, kind=entry.kind, end_user=end_user)
    request.state.caller = caller
    return caller


def asker(caller: Annotated[Caller, Depends(authenticate)]) -> Caller:
    """A caller that may ask and read the index (client and ui keys)."""
    if caller.kind not in ("client", "ui"):
        raise ProblemError("forbidden", "a metrics key may only read /metrics")
    return caller


def metrics_reader(caller: Annotated[Caller, Depends(authenticate)]) -> Caller:
    if caller.kind != "metrics" and caller.key_id != ANONYMOUS:
        raise ProblemError("forbidden", "/metrics needs a metrics key")
    return caller
