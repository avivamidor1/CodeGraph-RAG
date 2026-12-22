"""``codegraph users``: the admin's operations from a terminal (12.6).

It opens the app's own store (``APP_DATABASE_URL``, or the SQLite file) and calls the same
``Accounts`` methods as ``/v1/admin``, so the rules, the cap and the audit (actor ``cli``) are the
same. It needs no key: whoever can read the database's address is the admin. Emails are sent
before it returns; with ``EMAIL_BACKEND=log`` they are printed instead.
"""

import argparse
import sys

from codegraph.api.accounts import Accounts, Change, normalize_email
from codegraph.api.budget import usd
from codegraph.api.errors import ProblemError
from codegraph.api.mail import Email, LogMailer, deliver, make_mailer, probe_email
from codegraph.api.schemas import MAX_BUDGET_USD
from codegraph.api.store import MICROS, AppStore, StoreError, UserRow, open_store
from codegraph.api.turns import iso
from codegraph.config import Settings
from codegraph.target import ServeConfigError

ACTOR = "cli"


class _PrintMailer(LogMailer):
    def send(self, email: Email) -> None:
        print(f"--- not sent (EMAIL_BACKEND=log): to {email.to}: {email.subject}\n{email.text}---")


def run(args: argparse.Namespace, settings: Settings) -> int:
    try:
        store = open_store(settings, migrate=False)
    except Exception as exc:  # a connection error's text may hold the address: its kind only
        text = str(exc) if isinstance(exc, StoreError) else type(exc).__name__
        print(f"the store could not be opened: {text}", file=sys.stderr)
        return 1
    try:
        status = store.status()
        if status.applied < status.latest:
            print(
                f"{status.where}: migration {status.applied} of {status.latest} applied: "
                "start the API once, it applies the rest",
                file=sys.stderr,
            )
            return 1
        return _command(args, settings, store)
    except (ProblemError, ServeConfigError) as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        store.close()


def _command(args: argparse.Namespace, settings: Settings, store: AppStore) -> int:
    accounts, name = Accounts(settings, store), args.users_command
    if name == "list":
        _list(store.users(), args.status, settings.app_max_users)
        return 0
    if name == "test-email":
        to = normalize_email(args.to or settings.app_admin_email or "")
        if to is None:
            raise ProblemError("invalid-request", "give an address, or set APP_ADMIN_EMAIL")
        return _send(settings, store, (probe_email(to, accounts.public_url),))
    if name == "invite":
        email = normalize_email(args.email)
        if email is None:
            raise ProblemError("invalid-request", f"{args.email}: not a valid address")
        _check_amount(args.budget)
        make_mailer(settings)  # before anything changes: could the link be sent?
        return _done(settings, store, accounts.invite(email, args.budget, ACTOR))

    user = _find(store, args.user)
    if name == "ledger":
        for row in store.ledger(user.id):
            trace = f"  trace {row.trace_id}" if row.trace_id else ""
            print(f"{iso(row.at)}  {row.kind:<7} {row.micros / MICROS:+.4f}  {row.actor}{trace}")
        return 0
    if name == "budget":
        amount = args.add if args.add is not None else args.set
        _check_amount(amount)
        op = "add" if args.add is not None else "set" if args.set is not None else "reset-spent"
        return _done(settings, store, accounts.change_budget(user.id, op, amount, ACTOR))
    if name == "delete":
        if not args.yes:
            print(f"Delete {user.email}, their conversations and their ledger? No undo.")
            if input("Type the word delete to go on: ").strip() != "delete":
                print("nothing was deleted")
                return 1
        accounts.delete(user.id, ACTOR)
        print(f"deleted {user.email}")
        return 0
    if name in ("approve", "reject", "resend"):
        make_mailer(settings)
    operation = {
        "approve": accounts.approve,
        "reject": accounts.reject,
        "revoke": accounts.revoke,
        "restore": accounts.restore,
        "resend": accounts.resend_link,
    }[name]
    return _done(settings, store, operation(user.id, ACTOR))


def _check_amount(amount: float | None) -> None:
    if amount is not None and not 0 <= amount <= MAX_BUDGET_USD:
        raise ProblemError("invalid-request", f"an amount from 0 to {MAX_BUDGET_USD:g} USD")


def _find(store: AppStore, given: str) -> UserRow:
    user = store.user(int(given)) if given.isdecimal() else None
    if user is None:
        user = store.user_by_email(given.strip().lower())
    if user is None:
        raise ProblemError("not-found", f"no user {given}")
    return user


def _done(settings: Settings, store: AppStore, change: Change) -> int:
    print(_line(change.user))
    return _send(settings, store, change.emails)


def _send(settings: Settings, store: AppStore, emails: tuple[Email, ...]) -> int:
    failed = 0
    for email in emails:
        mailer = make_mailer(settings)
        if isinstance(mailer, LogMailer):
            mailer = _PrintMailer()
        error = deliver(mailer, store, email)
        if error:
            failed += 1
            print(f"the email to {email.to} was not sent: {error}", file=sys.stderr)
        elif not isinstance(mailer, LogMailer):
            print(f"emailed {email.to} ({email.kind})")
    return 1 if failed else 0


def _line(user: UserRow) -> str:
    seen = iso(user.last_seen)[:16] if user.last_seen is not None else "never"
    role = " (admin)" if user.role == "admin" else ""
    line = (
        f"{user.id:>4}  {user.status:<8}  ${usd(user.remaining_micros):.3f} left of "
        f"${user.budget_micros / MICROS:.2f}  last seen {seen:<16}  {user.email}{role}"
    )
    return line + (f"\n      last email failed: {user.email_error}" if user.email_error else "")


def _list(users: list[UserRow], status: str | None, places: int) -> None:
    for user in users:
        if status in (None, user.status):
            print(_line(user))
    taken = sum(u.status == "approved" and u.role == "user" for u in users)
    waiting = sum(u.status == "pending" for u in users)
    print(f"{taken} of {places} places taken, {waiting} waiting")
