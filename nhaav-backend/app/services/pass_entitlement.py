"""One rule, one place: access passes belong to CLIENT accounts only.

Nhaav has two separate paid surfaces:

  * CLIENTS buy access passes (MONTHLY -> 10 passes / 6 months,
    ANNUAL -> 100 passes / 12 months). A pass is one 6-hour session.
  * SUPPLIERS and SERVICE PROVIDERS buy marketplace SHOWCASE time per listing
    (₹1,000 for a month, ₹10,000 for a year) and hold no passes at all, so a
    pass balance, a pass session or a plan purchase must never exist for them.

Every path that can create a pass — a plan purchase (payment approval), the
admin manual grant, dev provisioning, or a legacy pack assignment — goes through
`ensure_pass_holder`, so the rule cannot drift from one entry point to another.
"""
from fastapi import HTTPException

from app.models.user import User, UserRole

PASSES_CLIENT_ONLY_CODE = "passes_client_only"
PASSES_CLIENT_ONLY_MESSAGE = (
    "Access passes are for clients only. Suppliers and service providers buy "
    "marketplace showcase time per listing instead (₹1,000 for a month, "
    "₹10,000 for a year); verify their listing payment in the Listing Fees "
    "queue."
)


def passes_client_only() -> HTTPException:
    """The single 422 every non-client pass issuance answers with."""
    return HTTPException(
        status_code=422,
        detail={
            "code": PASSES_CLIENT_ONLY_CODE,
            "message": PASSES_CLIENT_ONLY_MESSAGE,
        },
    )


def ensure_pass_holder(user: User | None) -> None:
    """Raise unless `user` is a CLIENT account.

    Admins are platform staff (no passes) and vendors pay per listing, so both
    are refused by the same `!= client` rule. A missing account is refused too:
    a pack nobody owns could never be used.
    """
    if user is None or user.role != UserRole.client:
        raise passes_client_only()
