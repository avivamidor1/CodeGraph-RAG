"""Email from the API (12.3's interface; 12.5 adds Resend, the templates and retries).

The accounts layer builds an ``Email`` and hands it to a ``Mailer``; the route sends it off
the request path, so a request's answer and its timing never depend on whether an email was
sent (no account enumeration by timing). The only backend here is ``LogMailer``, for
development: it writes the message, magic link included, to the log, which is why
production uses Resend (12.5).
"""

import logging
from dataclasses import dataclass
from typing import Protocol

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    text: str
    kind: str  # admin-request, approval-link, sign-in-link: for logs and tests


class Mailer(Protocol):
    def send(self, email: Email) -> None: ...


class LogMailer:
    """Development only: the message goes to the log (links too)."""

    def send(self, email: Email) -> None:
        logger.info("email (%s) to %s: %s\n%s", email.kind, email.to, email.subject, email.text)


def admin_request_email(admin: str, requester: str, public_url: str) -> Email:
    return Email(
        to=admin,
        subject=f"CodeGraph RAG: access requested by {requester}",
        text=(
            f"{requester} asked for access to the CodeGraph RAG demo.\n\n"
            f"Approve or reject it on the admin page: {public_url}/admin\n"
        ),
        kind="admin-request",
    )


def link_email(to: str, url: str, purpose: str, *, valid_for: str) -> Email:
    if purpose == "approval":
        subject = "Your access to the CodeGraph RAG demo"
        first = "Your request to try the CodeGraph RAG demo was approved."
    else:
        subject = "Your sign-in link for the CodeGraph RAG demo"
        first = "Here is the sign-in link you asked for."
    return Email(
        to=to,
        subject=subject,
        text=(
            f"{first}\n\nOpen this link to sign in (it works once, for {valid_for}):\n{url}\n\n"
            "If you did not ask for this, ignore this email.\n"
        ),
        kind=f"{purpose}-link",
    )
