"""
Authorization enforced where the work happens (the service layer), not just
by hiding buttons in the UI.

Usage::

    @staticmethod
    @require_admin
    def void_payment(...): ...

A call is allowed when the logged-in session's role is permitted. With no
session at all it is DENIED - code that legitimately runs outside a login
(first-run setup, migrations, scripts) wraps itself in ``system_context()``.
"""
from __future__ import annotations

import functools
import logging
import threading
from contextlib import contextmanager
from typing import Callable, Iterable

from shared.auth.session import get_session

_log = logging.getLogger("rafawa.security")

ADMIN_ROLES = frozenset({"admin", "pm"})

# Weigher workspace. The weigher records WHAT arrived (bags and kg); admin/cashier decide the
# price, take payment and finalize the intake. A weigher has no say in any of the latter.
WEIGH_ROLES = frozenset({"weigher", "admin", "pm"})          # may create tickets and record rounds
INTAKE_ROLES = frozenset({"admin", "pm", "cashier"})         # may verify, price, pay and finalize

# Independent Warehouse & Custody workspace (quantity-only; isolated from sales/purchases/prices).
# Warehouse staff, Cashiers (all actions audited for Admin), and Admin/PM may access it.
# Weighers cannot access it. Destructive/admin actions (void, delete, audit log) stay Admin-only.
WAREHOUSE_ROLES = frozenset({"warehouse", "cashier", "admin", "pm"})

# Which workspaces each role may open (anything unlisted is treated like an admin).
_WORKSPACES_BY_ROLE = {
    "cashier": frozenset({"cashier", "warehouse"}),
    "weigher": frozenset({"weigher"}),
    "warehouse": frozenset({"warehouse"}),
}


def workspace_allowed(role: str, workspace_key: str) -> bool:
    allowed = _WORKSPACES_BY_ROLE.get((role or "").strip().lower())
    return True if allowed is None else workspace_key in allowed


class PermissionDenied(PermissionError):
    """The current user's role may not perform this action."""


_state = threading.local()


@contextmanager
def system_context():
    """Trusted, non-interactive code path (setup, migration, maintenance script)."""
    previous = getattr(_state, "system", False)
    _state.system = True
    try:
        yield
    finally:
        _state.system = previous


def current_role() -> str:
    sess = get_session()
    return str(getattr(sess, "role", "") or "").strip().lower() if sess else ""


def has_role(*roles: str) -> bool:
    if getattr(_state, "system", False):
        return True
    return current_role() in {r.strip().lower() for r in roles}


def require_role(*roles: str) -> Callable:
    allowed = frozenset(r.strip().lower() for r in roles)

    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            if not getattr(_state, "system", False) and current_role() not in allowed:
                sess = get_session()
                _log.warning(
                    "DENIED %s: user=%s role=%r needs one of %s",
                    fn.__qualname__, getattr(sess, "username", None), current_role(), sorted(allowed))
                raise PermissionDenied(
                    "You do not have permission to do this. An administrator is required.")
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def require_admin(fn: Callable) -> Callable:
    return require_role(*ADMIN_ROLES)(fn)


def require_warehouse(fn: Callable) -> Callable:
    return require_role(*WAREHOUSE_ROLES)(fn)


def roles_allowed(roles: Iterable[str]) -> frozenset:
    return frozenset(r.strip().lower() for r in roles)
