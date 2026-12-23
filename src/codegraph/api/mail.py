"""Email from the API: the four messages, and the backends that send them (12.3, 12.5).

The accounts layer builds an ``Email`` and the app sends it off the request path
(``AppContext.send_email``), so a request's answer and its timing never depend on whether an
email was sent (no account enumeration by timing). ``make_mailer(settings)`` picks the backend:
- ``resend``: Resend's HTTP API. Tries again on a network error, a 5xx or a rate limit, with
  one idempotency key per message, so a try that did go through is not sent twice;
- ``log``, for development: writes the message, magic link included, to the log. It is
  refused where the links are real (``APP_USER_AUTH=on`` with a public ``APP_PUBLIC_URL``).

Every message has a plain-text and an HTML part with the same words. Nothing in them is
loaded from elsewhere: no images, no tracking.
"""

import html
import logging
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx

from codegraph.config import Settings
from codegraph.target import ServeConfigError

logger = logging.getLogger(__name__)

RESEND_URL = "https://api.resend.com/emails"
RETRY_DELAYS_S = (1.0, 3.0)  # waits between tries; a Retry-After wins, up to the cap
MAX_RETRY_AFTER_S = 10.0
TIMEOUT_S = 10.0
_ERROR_MAX = 200
_ADDRESS = re.compile(r"[^\s@<>()\"']+@[^\s@<>()\"']+")


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    text: str
    kind: str  # admin-request, approval-link, unknown-cost, ...: for logs and metrics
    html: str = ""
    user_id: int | None = None  # whom it is about: a failure is recorded on them


class MailError(RuntimeError):
    """An email was not sent. The message is for the admin and the log: it never holds the
    email's text (its link) or the API key."""


class Mailer(Protocol):
    def send(self, email: Email) -> None: ...


class LogMailer:
    """Development only: the message goes to the log (links too)."""

    def send(self, email: Email) -> None:
        logger.info("email (%s) to %s: %s\n%s", email.kind, email.to, email.subject, email.text)


class ResendMailer:
    def __init__(
        self,
        api_key: str,
        sender: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.sender, self.sleep = sender, sleep
        self._client = httpx.Client(
            transport=transport,
            timeout=TIMEOUT_S,
            # Resend refuses requests without a User-Agent (403, code 1010).
            headers={"Authorization": f"Bearer {api_key}", "User-Agent": "codegraph-api/1.0"},
        )

    def send(self, email: Email) -> None:
        """Send, or raise ``MailError`` once trying again is no use."""
        body: dict[str, Any] = {
            "from": self.sender,
            "to": [email.to],
            "subject": email.subject,
            "text": email.text,
        }
        if email.html:
            body["html"] = email.html
        headers = {"Idempotency-Key": uuid.uuid4().hex}
        for delay in (*RETRY_DELAYS_S, None):
            wait = delay
            try:
                response = self._client.post(RESEND_URL, json=body, headers=headers)
            except httpx.TransportError as exc:
                error = f"Resend is not reachable ({type(exc).__name__})"
            else:
                if response.is_success:
                    return
                name, error = _resend_error(response)
                if not _worth_retrying(response.status_code, name):
                    raise MailError(error)
                if delay is not None:
                    wait = _retry_after(response, delay)
            if wait is None:
                raise MailError(error)
            self.sleep(wait)

    def close(self) -> None:
        self._client.close()


def deliver(mailer: Mailer, store: Any, email: Email) -> str | None:
    """Send now; a failure is returned, logged and kept on the user the email is about, so
    the admin sees it and can send again. The next email that goes out clears it."""
    error = None
    try:
        mailer.send(email)
    except MailError as exc:
        error = str(exc)
    except Exception as exc:  # its text could hold anything: the kind only
        error = f"not sent ({type(exc).__name__})"
    if error:  # the user's id, never the address
        logger.error("email (%s) for user %s: %s", email.kind, email.user_id, error)
    if email.user_id is not None:
        store.set_email_error(email.user_id, error)
    return error


def _resend_error(response: httpx.Response) -> tuple[str, str]:
    """Resend's error name, and a short line for the admin."""
    try:
        data = response.json()
    except ValueError:
        data = None
    data = data if isinstance(data, dict) else {}
    name, message = str(data.get("name") or ""), str(data.get("message") or "")
    line = " ".join(f"Resend answered {response.status_code} {name}: {message}".split())
    line = _ADDRESS.sub("[address]", line)  # logs keep no addresses
    return name, line.rstrip(" :")[:_ERROR_MAX]


def _worth_retrying(status: int, name: str) -> bool:
    if status == 429:  # a spent quota is a 429 too: waiting seconds does not help
        return not name.endswith("quota_exceeded")
    # 409: our own earlier try with this key is still being handled
    return status >= 500 or (status == 409 and name == "concurrent_idempotent_requests")


def _retry_after(response: httpx.Response, default: float) -> float:
    try:
        return min(MAX_RETRY_AFTER_S, max(0.0, float(response.headers["retry-after"])))
    except (KeyError, ValueError):
        return default


def make_mailer(settings: Settings) -> Mailer:
    """The configured backend, or ``ServeConfigError`` where it could not do its job."""
    from codegraph.api.auth import is_loopback

    url = urlsplit(settings.app_public_url)
    local = is_loopback(url.hostname or "")
    if settings.app_user_auth == "on" and not local and url.scheme != "https":
        raise ServeConfigError("APP_PUBLIC_URL must be https: sign-in links carry a secret")
    if settings.email_backend == "log":
        if settings.app_user_auth == "on" and not local:
            raise ServeConfigError(
                "EMAIL_BACKEND=log writes sign-in links to the log and sends nothing: set "
                f"EMAIL_BACKEND=resend for {settings.app_public_url}"
            )
        return LogMailer()
    key = settings.resend_api_key.get_secret_value().strip() if settings.resend_api_key else ""
    sender = (settings.email_from or "").strip()
    missing = [n for n, v in (("RESEND_API_KEY", key), ("EMAIL_FROM", sender)) if not v]
    if missing:
        raise ServeConfigError(f"EMAIL_BACKEND=resend needs {' and '.join(missing)}")
    return ResendMailer(key, sender)


# --- The messages ------------------------------------------------------------------------


def _compose(
    paragraphs: list[str], *, button: tuple[str, str] | None = None, after: str = ""
) -> tuple[str, str]:
    """The text and HTML parts from the same words (escaped in the HTML). ``button`` is a
    (label, url), placed after the paragraphs; its address is also shown in full."""
    text = "\n\n".join(paragraphs)
    p = '<p style="margin:0 0 16px">{}</p>'
    parts = [p.format(html.escape(x)) for x in paragraphs]
    if button is not None:
        label, url = button
        text += f"\n{url}"
        href = html.escape(url, quote=True)
        parts.append(
            p.format(
                f'<a href="{href}" style="display:inline-block;padding:10px 18px;'
                "background:#1f4fd8;color:#ffffff;text-decoration:none;border-radius:6px"
                f'">{html.escape(label)}</a>'
            )
        )
        parts.append(
            '<p style="margin:0 0 16px;font-size:13px;color:#555555;word-break:break-all">'
            f"Or copy this address: {html.escape(url)}</p>"
        )
    if after:
        text += f"\n\n{after}"
        parts.append(f'<p style="margin:0;font-size:13px;color:#555555">{html.escape(after)}</p>')
    page = (
        '<!doctype html><html lang="en"><body style="margin:0;padding:24px;font:16px/1.5 '
        'system-ui,sans-serif;color:#1a1a1a"><div style="max-width:520px">'
        + "".join(parts)
        + "</div></body></html>"
    )
    return text + "\n", page


def admin_request_email(
    admin: str, requester: str, public_url: str, *, user_id: int | None = None
) -> Email:
    text, page = _compose(
        [
            f"{requester} asked for access to the CodeGraph RAG demo.",
            "Approve or reject it on the admin page:",
        ],
        button=("Open the admin page", f"{public_url}/admin"),
    )
    return Email(
        to=admin,
        subject=f"CodeGraph RAG: access requested by {requester}",
        text=text,
        html=page,
        kind="admin-request",
        user_id=user_id,
    )


def link_email(
    to: str, url: str, purpose: str, *, valid_for: str, user_id: int | None = None
) -> Email:
    if purpose == "approval":
        subject = "Your access to the CodeGraph RAG demo"
        first = "Your request to try the CodeGraph RAG demo was approved."
    else:
        subject = "Your sign-in link for the CodeGraph RAG demo"
        first = "Here is the sign-in link you asked for."
    text, page = _compose(
        [first, f"Open this link to sign in (it works once, for {valid_for}):"],
        button=("Sign in", url),
        after="If you did not ask for this, ignore this email.",
    )
    return Email(
        to=to, subject=subject, text=text, html=page, kind=f"{purpose}-link", user_id=user_id
    )


def probe_email(to: str, public_url: str) -> Email:
    """``codegraph users test-email``: is sending set up?"""
    text, page = _compose(
        ["Email from the CodeGraph RAG demo works.", f"Its links will point at {public_url}."]
    )
    return Email(to=to, subject="CodeGraph RAG: test email", text=text, html=page, kind="test")


def unknown_cost_email(admin: str, models: list[str]) -> Email:
    """To the admin when a run's cost could not be counted (12.10)."""
    text, page = _compose(
        [
            "A question on the CodeGraph RAG demo was answered, but its cost is not known: "
            f"there is no price for {', '.join(models) or 'one of its models'}.",
            "Until there is, every such question costs its user the full reserve, so budgets "
            "run out sooner than they should. The model behind an alias has probably changed.",
            "Add its price to LLM_PRICES_PER_MTOK and deploy the api service. This message "
            "comes at most once a day.",
        ]
    )
    return Email(
        to=admin,
        subject="CodeGraph RAG: a model has no price",
        text=text,
        html=page,
        kind="unknown-cost",
    )


def nightly_success_email(admin: str, result: Any, site: str) -> Email:
    """The served index moved to a new release (12.13)."""
    details = []
    if result.files_changed is not None and result.points is not None:
        details.append(
            f"{result.files_changed} files changed; the index went from {result.points[0]:,} to "
            f"{result.points[1]:,} parts. Embedding them cost ${result.cost_usd:.2f}."
        )
    text, page = _compose(
        [
            f"The CodeGraph RAG demo now answers from FastAPI {result.new} (it was {result.old}).",
            *details,
            "The new index was restored and searched before the switch, and the site was checked "
            "after it. Answer quality was measured on an earlier release; the site says so.",
        ],
        button=("Open the demo", site),
    )
    subject = f"CodeGraph RAG: updated to FastAPI {result.new}"
    return Email(to=admin, subject=subject, text=text, html=page, kind="nightly-success")


def nightly_failure_email(
    admin: str, reason: str, decision: Any, site: str, run_url: str | None
) -> Email:
    """The nightly update stopped (12.13)."""
    what = f" to FastAPI {decision.newest}" if decision is not None else ""
    text, page = _compose(
        [
            f"The nightly update of the CodeGraph RAG demo{what} did not finish.",
            f"Reason: {reason}.",
            "Unless the reason says otherwise, the site still serves the release it had. The "
            "runbook, docs/serving.md, says what to do.",
        ],
        button=("Open the job's log", run_url) if run_url else ("Open the demo", site),
    )
    subject = "CodeGraph RAG: the nightly update failed"
    return Email(to=admin, subject=subject, text=text, html=page, kind="nightly-failure")


def rejection_email(to: str, *, user_id: int | None = None) -> Email:
    """Sent when the admin rejects a request."""
    text, page = _compose(
        [
            "Thank you for your interest in the CodeGraph RAG demo.",
            "It is a small demo with few places, and your request was not approved this time.",
        ]
    )
    return Email(
        to=to,
        subject="Your request for the CodeGraph RAG demo",
        text=text,
        html=page,
        kind="rejection",
        user_id=user_id,
    )
