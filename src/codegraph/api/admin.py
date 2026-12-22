"""The admin's routes (12.6): who may use the demo, and with how much.

Each needs the signed-in admin's session (``admin_only``) and calls ``Accounts``, which has the
rules; ``codegraph users`` calls the same methods from a terminal. Emails go out in the
background: a user whose email failed shows ``email_error`` in the list, and
``.../links`` sends a new one.
"""

import asyncio
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from codegraph.api.accounts import Change, normalize_email
from codegraph.api.auth import Caller, admin_only
from codegraph.api.budget import usd
from codegraph.api.errors import ProblemError, problem_responses
from codegraph.api.schemas import (
    AdminUser,
    AdminUsers,
    BudgetChange,
    Invite,
    LedgerEntry,
    UserStatus,
)
from codegraph.api.store import MICROS, UserRow
from codegraph.api.turns import iso

ACCESS = ("unauthorized", "forbidden", "session-required", "access-revoked")
AdminDep = Annotated[Caller, Depends(admin_only)]

router = APIRouter(prefix="/v1/admin", tags=["admin"])


def admin_user_out(user: UserRow) -> AdminUser:
    return AdminUser(
        id=user.id,
        email=user.email,
        role=user.role,
        status=user.status,
        budget_usd=user.budget_micros / MICROS,
        spent_usd=user.spent_micros / MICROS,
        reserved_usd=user.reserved_micros / MICROS,
        remaining_usd=usd(user.remaining_micros),
        created_at=iso(user.created),
        decided_at=iso(user.decided) if user.decided is not None else None,
        last_seen_at=iso(user.last_seen) if user.last_seen is not None else None,
        email_error=user.email_error,
    )


async def _apply(request: Request, method: Callable[..., Change], *args: Any) -> AdminUser:
    """Run an operation in a thread, send its emails in the background, show the user."""
    change = await asyncio.to_thread(method, *args)
    for email in change.emails:
        request.app.state.ctx.send_email(email)
    return admin_user_out(change.user)


def _actor(caller: Caller) -> str:
    assert caller.user is not None
    return caller.user.owner


def _problems(*kinds: str) -> dict[int | str, dict[str, Any]]:
    return problem_responses(*ACCESS, "invalid-request", *kinds)


@router.get("/users", responses=_problems())
async def list_users(
    request: Request, caller: AdminDep, status: Annotated[UserStatus | None, Query()] = None
) -> AdminUsers:
    """Everyone, oldest first (or one status), with their budgets, and the places taken."""
    ctx = request.app.state.ctx
    users = await asyncio.to_thread(ctx.store.users)
    return AdminUsers(
        users=[admin_user_out(u) for u in users if status in (None, u.status)],
        places_taken=sum(u.status == "approved" and u.role == "user" for u in users),
        places=ctx.settings.app_max_users,
    )


@router.post("/users/{user_id}/approve", responses=_problems("not-found", "capacity-full"))
async def approve(user_id: int, request: Request, caller: AdminDep) -> AdminUser:
    """Approve a request and email the link. Approving again changes and sends nothing."""
    return await _apply(request, request.app.state.ctx.accounts.approve, user_id, _actor(caller))


@router.post("/users/{user_id}/reject", responses=_problems("not-found", "wrong-state"))
async def reject(user_id: int, request: Request, caller: AdminDep) -> AdminUser:
    """Reject a pending request and email a short answer."""
    return await _apply(request, request.app.state.ctx.accounts.reject, user_id, _actor(caller))


@router.post("/users/{user_id}/revoke", responses=_problems("not-found", "wrong-state"))
async def revoke(user_id: int, request: Request, caller: AdminDep) -> AdminUser:
    """End an approved user's access at once, sessions and links included. Frees a place."""
    return await _apply(request, request.app.state.ctx.accounts.revoke, user_id, _actor(caller))


@router.post(
    "/users/{user_id}/restore", responses=_problems("not-found", "wrong-state", "capacity-full")
)
async def restore(user_id: int, request: Request, caller: AdminDep) -> AdminUser:
    """Undo a revoke (it takes a place). No email: they can ask for a sign-in link."""
    return await _apply(request, request.app.state.ctx.accounts.restore, user_id, _actor(caller))


@router.post(
    "/users/{user_id}/links", status_code=202, responses=_problems("not-found", "wrong-state")
)
async def resend_link(user_id: int, request: Request, caller: AdminDep) -> AdminUser:
    """Email an approved user a new link; the older unused one stops working."""
    method = request.app.state.ctx.accounts.resend_link
    return await _apply(request, method, user_id, _actor(caller))


@router.post("/users/{user_id}/budget", responses=_problems("not-found"))
async def change_budget(
    user_id: int, body: BudgetChange, request: Request, caller: AdminDep
) -> AdminUser:
    """Add to a budget, set it, or reset what was spent."""
    method = request.app.state.ctx.accounts.change_budget
    return await _apply(request, method, user_id, body.op, body.usd, _actor(caller))


@router.get("/users/{user_id}/ledger", responses=_problems("not-found"))
async def ledger(user_id: int, request: Request, caller: AdminDep) -> list[LedgerEntry]:
    """Every change to a user's money, oldest first."""
    store = request.app.state.ctx.store
    if await asyncio.to_thread(store.user, user_id) is None:
        raise ProblemError("not-found", "no such user")
    rows = await asyncio.to_thread(store.ledger, user_id)
    return [
        LedgerEntry(
            kind=r.kind, usd=r.micros / MICROS, at=iso(r.at), actor=r.actor, trace_id=r.trace_id
        )
        for r in rows
    ]


@router.delete("/users/{user_id}", status_code=204, responses=_problems("not-found", "wrong-state"))
async def delete_user(user_id: int, request: Request, caller: AdminDep) -> Response:
    """Delete a user and their data here. Their traces in Langfuse expire on their own."""
    await asyncio.to_thread(request.app.state.ctx.accounts.delete, user_id, _actor(caller))
    return Response(status_code=204)


@router.post("/invites", responses=_problems("capacity-full"))
async def invite(body: Invite, request: Request, caller: AdminDep) -> AdminUser:
    """Approve an address that did not ask (or is waiting) and email the link."""
    email = normalize_email(body.email)
    if email is None:
        raise ProblemError("invalid-request", "email: not a valid address")
    method = request.app.state.ctx.accounts.invite
    return await _apply(request, method, email, body.budget_usd, _actor(caller))
