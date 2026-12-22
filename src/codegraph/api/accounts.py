"""People and their access (12.3): access requests, magic links and sessions.

Every rule lives here and in the store, never in the UI:
- **A request** for an unknown address makes a pending user and tells the admin, once. A known
  address changes nothing. Past ``APP_MAX_PENDING`` waiting requests, nothing is stored.
- **A sign-in link** is sent only to an approved user. Every public answer is the same,
  whatever the address, and emails go out off the request path, so neither the answer nor
  its timing says which addresses exist.
- **Links** are single use (approval 7 days, sign-in 30 minutes); a newer link of the same
  purpose cancels the older. Redeeming one makes a session (30 days). Only digests are kept.
- **Limits** on the public routes: per client IP an hour (429 past it) and per address a day
  (past it, requests are dropped silently: a 429 there would say something about the
  address).

Methods block (they call the store): run them in a thread. They return the emails to send;
the caller sends them in the background.
"""

import re
from dataclasses import dataclass
from typing import Literal

from codegraph.api.errors import ProblemError
from codegraph.api.limits import QuotaLimiter
from codegraph.api.mail import Email, admin_request_email, link_email
from codegraph.api.store import AppStore, Redeemed, UserRow, to_micros
from codegraph.config import Settings

_EMAIL = re.compile(
    r"^[^@\s]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)


def normalize_email(raw: str) -> str | None:
    """Trimmed and lower-cased, or None when it does not look like an address."""
    email = raw.strip().lower()
    if len(email) > 254 or not _EMAIL.match(email):
        return None
    return email


def _duration(seconds: float) -> str:
    if seconds >= 86_400 and seconds % 86_400 == 0:
        days = int(seconds // 86_400)
        return f"{days} day{'s' if days != 1 else ''}"
    if seconds >= 3600 and seconds % 3600 == 0:
        hours = int(seconds // 3600)
        return f"{hours} hour{'s' if hours != 1 else ''}"
    return f"{round(seconds / 60)} minutes"


@dataclass(frozen=True)
class Outcome:
    """What a public call decided, and the emails to send for it (the caller sends them)."""

    emails: tuple[Email, ...] = ()
    note: str = ""  # for logs and tests only: never shown to the caller


class Accounts:
    def __init__(self, settings: Settings, store: AppStore) -> None:
        self.settings, self.store = settings, store
        self.per_ip = QuotaLimiter(settings.app_public_per_ip_hour, 3600)
        self.per_email = QuotaLimiter(settings.app_public_per_email_day, 86_400)
        admin = settings.app_admin_email
        self.admin_email = normalize_email(admin) if admin else None

    @property
    def public_url(self) -> str:
        return self.settings.app_public_url.rstrip("/")

    def link_url(self, token: str) -> str:
        return f"{self.public_url}/auth?t={token}"

    def ensure_admin(self) -> UserRow | None:
        if self.admin_email is None:
            return None
        return self.store.ensure_admin(
            self.admin_email, budget_micros=to_micros(self.settings.app_default_budget_usd)
        )

    def _limit(self, client_ip: str, email: str) -> bool:
        """Raise 429 past the IP's limit; False (drop silently) past the address's."""
        if not self.per_ip.allow(client_ip):
            raise ProblemError(
                "rate-limited",
                f"at most {self.settings.app_public_per_ip_hour} requests an hour",
                retry_after=self.per_ip.retry_after(client_ip),
            )
        return self.per_email.allow(email)

    def request_access(self, email: str, client_ip: str) -> Outcome:
        if not self._limit(client_ip, email):
            return Outcome(note="dropped: per-email limit")
        result = self.store.request_access(
            email,
            budget_micros=to_micros(self.settings.app_default_budget_usd),
            max_pending=self.settings.app_max_pending,
        )
        if result != "created" or self.admin_email is None:
            return Outcome(note=result)
        user = self.store.user_by_email(email)
        return Outcome(
            emails=(
                admin_request_email(
                    self.admin_email, email, self.public_url, user_id=user.id if user else None
                ),
            ),
            note=result,
        )

    def request_sign_in_link(self, email: str, client_ip: str) -> Outcome:
        if not self._limit(client_ip, email):
            return Outcome(note="dropped: per-email limit")
        user = self.store.user_by_email(email)
        if user is None or user.status != "approved":
            return Outcome(note="not approved")
        return Outcome(emails=(self.link_for(user, "sign-in"),), note="sent")

    def link_for(self, user: UserRow, purpose: Literal["approval", "sign-in"]) -> Email:
        """A fresh link for ``user`` and the email that carries it (12.6 sends approvals)."""
        if purpose == "approval":
            ttl = self.settings.app_approval_link_ttl_h * 3600
        else:
            ttl = self.settings.app_signin_link_ttl_min * 60
        token = self.store.issue_token(user.id, purpose, ttl)
        return link_email(
            user.email,
            self.link_url(token),
            purpose,
            valid_for=_duration(ttl),
            user_id=user.id,
        )

    def redeem(self, token: str) -> Redeemed:
        redeemed = self.store.redeem_token(token, self.settings.app_session_ttl_d * 86_400)
        if redeemed is None:
            raise ProblemError(
                "link-invalid", "this link is not valid: it was used, it expired, or it is wrong"
            )
        return redeemed
