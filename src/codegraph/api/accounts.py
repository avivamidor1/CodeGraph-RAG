"""People and their access (12.3): access requests, magic links and sessions.

Every rule lives here and in the store, never in the UI:
- **A request** for an unknown address makes a pending user and tells the admin, once. A known
  address changes nothing. Past ``APP_MAX_PENDING`` waiting requests, nothing is stored.
- **A sign-in link** is sent only to an approved user. Every public answer is the same,
  whatever the address, and emails go out off the request path, so neither the answer nor
  its timing says which addresses exist.
- **Links** are single use (approval 7 days, sign-in 30 minutes); a newer link of the same
  purpose cancels the older. Redeeming one makes a session (30 days). Only digests are kept.
  The work behind an answer differs (a link is written, a request stored), so the routes
  also answer no sooner than ``PUBLIC_ANSWER_S`` (12.12).
- **Limits** on the public routes: per client IP an hour (429 past it; an IPv6 network of 64
  bits, one connection's usual share, counts as one) and per address a day (past it, requests
  are dropped silently: a 429 there would say something about the address). Asking for access
  and for a link are counted apart, so requests in someone's name do not use up their links.

- **The admin's operations** (12.6), the same for the API and ``codegraph users``: at most
  ``APP_MAX_USERS`` approved users, the admin not counted; the admin cannot be rejected,
  revoked or deleted.

Methods block (they call the store): run them in a thread. They return the emails to send;
the caller sends them in the background.
"""

import ipaddress
import re
from dataclasses import dataclass
from typing import Literal

from codegraph.api.errors import ProblemError
from codegraph.api.limits import QuotaLimiter
from codegraph.api.mail import Email, admin_request_email, link_email, rejection_email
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


def ip_bucket(client_ip: str) -> str:
    """What the per-IP limit counts: an IPv4 address, or an IPv6 address's /64, since one
    connection holds all of it and could otherwise send each request from another address."""
    try:
        ip = ipaddress.ip_address(client_ip)
    except ValueError:  # no address known: they share one
        return client_ip
    if isinstance(ip, ipaddress.IPv4Address):
        return str(ip)
    if ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)
    return str(ipaddress.ip_network((ip, 64), strict=False))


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


@dataclass(frozen=True)
class Change:
    """What an admin operation left, and the emails to send for it."""

    user: UserRow
    emails: tuple[Email, ...] = ()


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

    def _limit(self, client_ip: str, email: str, what: str) -> bool:
        """Raise 429 past the IP's limit; False (drop silently) past the address's."""
        client_ip = ip_bucket(client_ip)
        if not self.per_ip.allow(client_ip):
            raise ProblemError(
                "rate-limited",
                f"at most {self.settings.app_public_per_ip_hour} requests an hour",
                retry_after=self.per_ip.retry_after(client_ip),
            )
        return self.per_email.allow(f"{what}:{email}")

    def request_access(self, email: str, client_ip: str) -> Outcome:
        if not self._limit(client_ip, email, "access"):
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
        if not self._limit(client_ip, email, "link"):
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

    # --- the admin's operations (12.6). ``actor`` goes in the audit: user:<id> or cli ---------

    def _person(self, user_id: int) -> UserRow:
        user = self.store.user(user_id)
        if user is None:
            raise ProblemError("not-found", "no such user")
        return user

    def _not_admin(self, user_id: int) -> UserRow:
        user = self._person(user_id)
        if user.role == "admin":
            raise ProblemError("wrong-state", "that is the admin (APP_ADMIN_EMAIL)")
        return user

    def _placed(self, outcome: str, user: UserRow | None) -> UserRow:
        if outcome == "full":
            raise ProblemError(
                "capacity-full",
                f"every place is taken ({self.settings.app_max_users}): revoke someone first",
            )
        if user is None:
            raise ProblemError("not-found", "no such user")
        return user

    def approve(self, user_id: int, actor: str) -> Change:
        """A place and the approval link. Approving twice sends nothing more."""
        outcome, user = self.store.approve(
            user_id=user_id, max_users=self.settings.app_max_users, actor=actor
        )
        user = self._placed(outcome, user)
        if outcome == "unchanged":
            return Change(user)
        return Change(user, (self.link_for(user, "approval"),))

    def invite(self, email: str, budget_usd: float | None, actor: str) -> Change:
        """An approval without a request. Someone who already has a place gets a new link."""
        default = to_micros(
            self.settings.app_default_budget_usd if budget_usd is None else budget_usd
        )
        outcome, user = self.store.approve(
            invite=(email, default), max_users=self.settings.app_max_users, actor=actor
        )
        user = self._placed(outcome, user)
        if budget_usd is not None and user.budget_micros != default:  # they were known already
            user = self.change_budget(user.id, "set", budget_usd, actor).user
        return Change(user, (self._fresh_link(user),))

    def reject(self, user_id: int, actor: str) -> Change:
        user = self._not_admin(user_id)
        changed = self.store.set_status(user_id, "rejected", actor=actor, only_from="pending")
        if changed is None:
            raise ProblemError("wrong-state", f"only a request can be rejected: {user.status}")
        return Change(changed, (rejection_email(changed.email, user_id=changed.id),))

    def revoke(self, user_id: int, actor: str) -> Change:
        """Access ends at once: their sessions and unused links go too. No email."""
        user = self._not_admin(user_id)
        changed = self.store.set_status(user_id, "revoked", actor=actor, only_from="approved")
        if changed is None:
            raise ProblemError(
                "wrong-state", f"only an approved user can be revoked: {user.status}"
            )
        return Change(changed)

    def restore(self, user_id: int, actor: str) -> Change:
        """Undo a revoke, if there is a place. No email: they can ask for a sign-in link."""
        outcome, user = self.store.approve(
            user_id=user_id,
            max_users=self.settings.app_max_users,
            actor=actor,
            only_from="revoked",
        )
        user = self._placed(outcome, user)
        if outcome == "unchanged":
            raise ProblemError("wrong-state", f"only a revoked user can be restored: {user.status}")
        return Change(user)

    def _fresh_link(self, user: UserRow) -> Email:
        """The long-lived approval link until they have signed in once, then a sign-in link."""
        return self.link_for(user, "approval" if user.last_seen is None else "sign-in")

    def resend_link(self, user_id: int, actor: str) -> Change:
        user = self._person(user_id)
        if user.status != "approved":
            raise ProblemError("wrong-state", f"only an approved user gets a link: {user.status}")
        self.store.record_event(user_id, actor, "link-resent")
        return Change(user, (self._fresh_link(user),))

    def change_budget(
        self,
        user_id: int,
        op: Literal["add", "set", "reset-spent"],
        usd: float | None,
        actor: str,
    ) -> Change:
        user = self.store.change_budget(user_id, op, to_micros(usd or 0.0), actor=actor)
        if user is None:
            raise ProblemError("not-found", "no such user")
        return Change(user)

    def delete(self, user_id: int, actor: str) -> None:
        self._not_admin(user_id)
        outcome = self.store.delete_user(user_id, actor=actor)
        if outcome == "busy":
            raise ProblemError(
                "wrong-state", "a question of theirs is being answered: try again in a moment"
            )
        if outcome == "missing":
            raise ProblemError("not-found", "no such user")

    def redeem(self, token: str) -> Redeemed:
        redeemed = self.store.redeem_token(token, self.settings.app_session_ttl_d * 86_400)
        if redeemed is None:
            raise ProblemError(
                "link-invalid", "this link is not valid: it was used, it expired, or it is wrong"
            )
        return redeemed
