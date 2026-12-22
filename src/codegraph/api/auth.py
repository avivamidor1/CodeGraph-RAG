"""Who is calling (Stage 10.5, D3 as refined in 10.1).

Callers send ``Authorization: Bearer <key>``. The service stores only each key's SHA-256
(``APP_API_KEYS``) and compares digests in constant time against every entry, so neither the
key nor which entry nearly matched leaks through timing. A ``ui`` key may also send
``X-End-User`` (an opaque id of its visitor), which the rate limit then counts apart;
``metrics`` keys may only read ``/metrics``.

``APP_AUTH=off`` makes every caller ``anonymous``; the app refuses to start that way unless
``APP_HOST`` is a loopback address.

12.3: a ``ui`` key (or an anonymous caller) may also send ``X-User-Session``, a signed-in
person's session token; the caller then carries that user, who owns their conversations and
traces. With ``APP_USER_AUTH=on`` a ``ui`` key may run and read only for a signed-in user
(``session-required``). A ``ui`` key may also send ``X-Client-IP``, the visitor's address,
which the public routes' limits count by; from anyone else it is ignored.
"""

import hashlib
import hmac
import ipaddress
import re
import secrets
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from codegraph.api.errors import ProblemError
from codegraph.api.store import UserRow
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
    user: UserRow | None = None  # the signed-in person (12.3)
    client_ip: str | None = field(default=None, compare=False)
    session_given: bool = False  # an X-User-Session was sent (valid or not)

    @property
    def limit_key(self) -> str:
        """Whom the rate limit counts: the user, else the key or the key's end user."""
        if self.user is not None:
            return self.user.owner
        return f"{self.key_id}/{self.end_user}" if self.end_user else self.key_id

    @property
    def owner(self) -> str:
        """Who owns conversations and traces: the signed-in user (``user:<id>``), else the
        key or the key's end user for a ui key, so one visitor of the UI cannot reach
        another's even with its id (10.14)."""
        return self.limit_key

    @property
    def sees_trace_links(self) -> bool:
        """Whether answers link to their trace in Langfuse (12.10): not for the demo's users,
        who could not open it. The admin does, and so do keys used without sign-in."""
        return self.user is None or self.user.role == "admin"

    @property
    def trace_user(self) -> str:
        """Langfuse's user id for this caller's traces: never an email."""
        return self.user.owner if self.user is not None else self.key_id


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
        caller = _with_person(request, Caller(key_id=ANONYMOUS, kind="client"))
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
        if entry.kind == "ui":
            caller = _with_person(request, caller)
    request.state.caller = caller
    return caller


def _with_person(request: Request, caller: Caller) -> Caller:
    """Add the visitor's address and the signed-in user, when sent (a ui key, or no auth)."""
    ip = request.headers.get("x-client-ip")
    client_ip = None
    if ip:
        try:
            client_ip = str(ipaddress.ip_address(ip.strip()))
        except ValueError:
            raise ProblemError("invalid-request", "X-Client-IP: an IP address") from None
    token = request.headers.get("x-user-session")
    user = None
    if token:
        user = request.app.state.ctx.store.session_user(token)
        if user is not None and user.status != "approved":
            raise ProblemError("access-revoked", "access to this demo was withdrawn")
    return Caller(
        key_id=caller.key_id,
        kind=caller.kind,
        end_user=caller.end_user,
        user=user,
        client_ip=client_ip,
        session_given=bool(token),
    )


def reader(caller: Annotated[Caller, Depends(authenticate)]) -> Caller:
    """A client or ui key, signed in or not: the public routes and /v1/index."""
    if caller.kind not in ("client", "ui"):
        raise ProblemError("forbidden", "a metrics key may only read /metrics")
    return caller


def asker(request: Request, caller: Annotated[Caller, Depends(reader)]) -> Caller:
    """A caller that may ask and read: client keys, and ui keys (with APP_USER_AUTH=on, only
    for a signed-in user)."""
    settings: Settings = request.app.state.ctx.settings
    if settings.app_user_auth == "on" and caller.kind == "ui" and caller.user is None:
        raise _session_required(caller)
    return caller


def signed_in(caller: Annotated[Caller, Depends(reader)]) -> Caller:
    """A signed-in person (12.3), whatever APP_USER_AUTH says."""
    if caller.user is None:
        raise _session_required(caller)
    return caller


def admin_only(caller: Annotated[Caller, Depends(signed_in)]) -> Caller:
    """The signed-in admin (12.6): the user whose address is ``APP_ADMIN_EMAIL``."""
    if caller.user is None or caller.user.role != "admin":
        raise ProblemError("forbidden", "only the demo's admin may do that")
    return caller


def _session_required(caller: Caller) -> ProblemError:
    if caller.session_given:
        return ProblemError("session-required", "the session expired or is not valid: sign in")
    return ProblemError("session-required", "sign in first")


def metrics_reader(caller: Annotated[Caller, Depends(authenticate)]) -> Caller:
    if caller.kind != "metrics" and caller.key_id != ANONYMOUS:
        raise ProblemError("forbidden", "/metrics needs a metrics key")
    return caller
