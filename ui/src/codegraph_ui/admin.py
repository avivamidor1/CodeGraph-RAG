"""The admin's page (12.7): who may use the demo, and with how much. Every button is one call to
``/v1/admin/...``; the API decides who the admin is and what each person's state allows.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from nicegui import ui

from codegraph_ui.api import Api, ApiError
from codegraph_ui.models import AdminUser, AdminUsers, Me, Problem
from codegraph_ui.people import UNREACHABLE, problem_text, sign_out
from codegraph_ui.settings import UiSettings

GROUPS = [
    ("Waiting for an answer", ("pending",)),
    ("Has access", ("approved",)),
    ("No access", ("revoked", "rejected")),
]
LEDGER = {
    "run": "Question",
    "turn": "Question",
    "expired": "Interrupted question",
    "grant": "Added to the budget",
    "set": "Budget changed",
    "reset": "Spent amount reset",
}


def admin_problem(problem: Problem) -> str:
    """The admin gets the API's own explanation where it has one."""
    if problem.kind in ("capacity-full", "wrong-state", "invalid-request", "not-found"):
        return problem.detail or problem.title
    return problem_text(problem)


def when(iso: str | None) -> str:
    return iso[:16].replace("T", " ") + " UTC" if iso else "never"


class AdminPage:
    def __init__(self, settings: UiSettings, api: Api, me: Me | None = None) -> None:
        self.settings, self.api, self.me = settings, api, me
        self.shown: AdminUsers | None = None

    async def build(self) -> None:
        with ui.header().classes("cg-header items-center justify-between"):
            ui.label(f"{self.settings.title}: admin").classes("text-lg font-semibold")
            with ui.row().classes("gap-1 items-center"):
                if self.me:
                    ui.label(self.me.email).classes("cg-muted text-sm break-all")
                ui.button("Ask a question", on_click=lambda: ui.navigate.to("/")).props(
                    "flat color=white"
                )
                ui.button("Sign out", on_click=lambda: sign_out(self.api)).props("flat color=white")
        with ui.column().classes("w-full max-w-4xl mx-auto gap-5 py-4"):
            with ui.row().classes("w-full items-center justify-between"):
                self.places = ui.label("").classes("cg-budget text-lg")
                ui.button("Invite someone", icon="person_add", on_click=self.invite).props(
                    "unelevated text-color=dark"
                )
            self.error = ui.label("").classes("cg-error")
            self.list = ui.column().classes("w-full gap-5")
        self.dialogs = ui.element("div")
        await self.refresh()
        # new requests, and emails that failed after their answer
        ui.timer(15.0, self.refresh, immediate=False)

    async def refresh(self) -> None:
        try:
            users = await self.api.users()
        except ApiError as err:
            self.error.set_text(admin_problem(err.problem))
            return
        except Exception:
            self.error.set_text(UNREACHABLE)
            return
        self.error.set_text("")
        if users == self.shown:  # leave the buttons alone when nothing changed
            return
        self.shown = users
        self.places.set_text(f"{users.places_taken} of {users.places} places taken")
        self.list.clear()
        with self.list:
            for title, statuses in GROUPS:
                people = [u for u in users.users if u.status in statuses]
                if not people and "pending" not in statuses:
                    continue
                with ui.card().classes("cg-card w-full p-5 gap-0"):
                    ui.label(f"{title} ({len(people)})").classes("font-semibold")
                    if not people:
                        ui.label("Nobody is waiting.").classes("cg-muted text-sm pt-2")
                    for user in people:
                        self.row(user)

    def row(self, user: AdminUser) -> None:
        with ui.row().classes("cg-user w-full items-center justify-between gap-3"):
            with ui.column().classes("gap-0 min-w-0"):
                with ui.row().classes("items-center gap-2"):
                    ui.label(user.email).classes("break-all")
                    if user.role == "admin":
                        ui.badge("admin", color=None).classes("cg-badge cg-status-refused")
                    if user.status in ("revoked", "rejected"):
                        ui.badge(user.status, color=None).classes("cg-badge cg-status-refused")
                if user.status == "pending":
                    detail = f"asked {when(user.created_at)}"
                else:
                    detail = (
                        f"${user.remaining_usd:.3f} left of ${user.budget_usd:.2f}, "
                        f"last seen {when(user.last_seen_at)}"
                    )
                ui.label(detail).classes("cg-muted cg-budget text-xs")
                if user.email_error:
                    ui.label(f"The last email failed: {user.email_error}").classes(
                        "cg-error text-xs"
                    )
            with ui.row().classes("gap-1"):
                self.actions(user)

    def actions(self, user: AdminUser) -> None:
        def button(text: str, done: str, action: str, props: str = "flat dense") -> None:
            async def click() -> None:
                await self.call(lambda: self.api.user_action(user.id, action), done)

            ui.button(text, on_click=click).props(props)

        main = "unelevated dense text-color=dark padding='4px 12px'"
        if user.status in ("pending", "rejected"):
            button("Approve", f"Approved: a link goes to {user.email}.", "approve", main)
        if user.status == "pending":
            button("Reject", f"Rejected: {user.email} is told by email.", "reject")
        if user.status == "revoked":
            button("Restore", f"{user.email} has access again.", "restore", main)
        if user.status == "approved":
            button("New link", f"A new link goes to {user.email}.", "links")
            ui.button("Budget", on_click=lambda: self.budget(user)).props("flat dense")
        if user.status != "pending":
            ui.button("History", on_click=lambda: self.history(user)).props("flat dense")
        if user.role != "admin":
            if user.status == "approved":
                button("Revoke", f"{user.email} no longer has access.", "revoke")
            ui.button("Delete", on_click=lambda: self.delete(user)).props(
                "flat dense color=negative"
            )

    async def call(self, action: Callable[[], Awaitable[Any]], done: str) -> bool:
        """One API call, its outcome said, the list read again."""
        try:
            await action()
        except ApiError as err:
            ui.notify(admin_problem(err.problem), type="warning")
            await self.refresh()
            return False
        except Exception:
            ui.notify(UNREACHABLE, type="warning")
            return False
        ui.notify(done)
        await self.refresh()
        return True

    # --- dialogs, in a place of their own: the list is redrawn while one is open -------------

    def invite(self) -> None:
        with self.dialogs, ui.dialog(value=True) as dialog, ui.card().classes("cg-card p-5 gap-4"):
            dialog.on("hide", dialog.delete)
            ui.label("Invite someone").classes("text-lg font-semibold")
            email = ui.input("Email address").props("outlined dark type=email")
            email.classes("cg-input w-full")
            budget = ui.number("Budget in $ (empty: the default)", min=0, max=100, step=0.1)
            budget.props("outlined dark").classes("cg-input w-full")

            async def send() -> None:
                address = (email.value or "").strip()
                if await self.call(
                    lambda: self.api.invite(address, budget.value),
                    f"Invited: a link goes to {address}.",
                ):
                    dialog.close()

            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                ui.button("Send invitation", on_click=send).props("unelevated text-color=dark")

    def budget(self, user: AdminUser) -> None:
        with self.dialogs, ui.dialog(value=True) as dialog, ui.card().classes("cg-card p-5 gap-4"):
            dialog.on("hide", dialog.delete)
            ui.label(f"Budget of {user.email}").classes("text-lg font-semibold break-all")
            ui.label(
                f"${user.budget_usd:.2f} in all, ${user.spent_usd:.3f} spent, "
                f"${user.remaining_usd:.3f} left."
            ).classes("cg-muted cg-budget")
            amount = ui.number("Amount in $", value=0.3, min=0, max=100, step=0.1)
            amount.props("outlined dark").classes("cg-input w-full")

            async def change(op: str) -> None:
                usd = None if op == "reset-spent" else amount.value or 0
                if await self.call(
                    lambda: self.api.change_budget(user.id, op, usd),
                    f"The budget of {user.email} changed.",
                ):
                    dialog.close()

            with ui.row().classes("w-full justify-end gap-1"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                ui.button("Reset spent to 0", on_click=lambda: change("reset-spent")).props("flat")
                ui.button("Set total", on_click=lambda: change("set")).props("outline")
                ui.button("Add", on_click=lambda: change("add")).props("unelevated text-color=dark")

    async def history(self, user: AdminUser) -> None:
        try:
            rows = await self.api.ledger(user.id)
        except ApiError as err:
            ui.notify(admin_problem(err.problem), type="warning")
            return
        except Exception:
            ui.notify(UNREACHABLE, type="warning")
            return
        with self.dialogs, ui.dialog(value=True) as dialog, ui.card().classes("cg-card p-5 gap-3"):
            dialog.on("hide", dialog.delete)
            ui.label(f"History of {user.email}").classes("text-lg font-semibold break-all")
            if not rows:
                ui.label("No questions or budget changes yet.").classes("cg-muted")
            with ui.column().classes("w-full gap-1 max-h-96 overflow-y-auto flex-nowrap"):
                for r in reversed(rows):
                    with ui.row().classes("w-full justify-between no-wrap text-sm"):
                        ui.label(f"{when(r.at)}  {LEDGER.get(r.kind, r.kind)}")
                        ui.label(f"{'-' if r.usd < 0 else ''}${abs(r.usd):.4f}").classes(
                            "cg-budget cg-mono"
                        )
            ui.button("Close", on_click=dialog.close).props("flat").classes("self-end")

    def delete(self, user: AdminUser) -> None:
        with self.dialogs, ui.dialog(value=True) as dialog, ui.card().classes("cg-card p-5 gap-4"):
            dialog.on("hide", dialog.delete)
            ui.label(f"Delete {user.email}?").classes("text-lg font-semibold break-all")
            ui.label("Their conversations and history go too. This cannot be undone.")

            async def confirm() -> None:
                if await self.call(lambda: self.api.delete_user(user.id), f"Deleted {user.email}."):
                    dialog.close()

            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                ui.button("Delete them and their data", on_click=confirm).props(
                    "unelevated color=negative text-color=dark"
                )
