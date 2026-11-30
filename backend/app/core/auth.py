"""
Who is calling, and may they see this hotel's data.

One credential: a staff JWT, from the httpOnly session cookie or an
`Authorization: Bearer` header (for scripts). It carries a user id, a role
and a hotel_id, so every request is scoped to one property and attributable
to one person.

The shared `STAFF_API_TOKEN` that preceded accounts is gone. It carried no
identity and granted cross-tenant access because there was nothing in it to
scope by - a second, weaker door into the same rooms. An `X-Staff-Token`
header is now simply ignored.

FAILS CLOSED. If JWT_SECRET is not configured, the gated endpoints return
503 rather than allowing the request. A gate that disappears when
misconfigured is how an open dashboard reaches production.
"""
from __future__ import annotations

from dataclasses import dataclass

from fastapi import Cookie, Depends, Header, HTTPException, Request, status

from app.core.security import (
    InvalidToken,
    SecurityNotConfigured,
    auth_configured,
    decode_token,
)

#: httpOnly. Read by the API on every request and by Next.js middleware,
#: server-side, to gate /staff routes. Page scripts cannot see it.
COOKIE_NAME = "hos_staff_session"


@dataclass(frozen=True)
class Principal:
    """The authenticated caller.

    `hotel_id is None` means cross-tenant: a platform admin. Everyone else
    is pinned to one property.
    """

    user_id: int | None
    email: str
    role: str
    hotel_id: int | None
    method: str  # "jwt"

    @property
    def is_cross_tenant(self) -> bool:
        return self.hotel_id is None

    def may_access(self, hotel_id: int) -> bool:
        return self.is_cross_tenant or self.hotel_id == hotel_id

    def assert_may_access(self, hotel_id: int) -> None:
        """404, not 403, on a mismatch.

        Deliberate: 403 confirms the hotel exists, which lets a logged-in
        user at one property enumerate the others. To a caller with no
        business here, the resource should simply not be there (NFR-3).
        """
        if not self.may_access(hotel_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Hotel {hotel_id} not found",
            )


def _unauthorised(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _bearer(authorization: str) -> str:
    scheme, _, token = (authorization or "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


async def require_staff(
    request: Request,
    authorization: str = Header(default=""),
    session_cookie: str = Cookie(default="", alias=COOKIE_NAME),
) -> Principal:
    """Resolve the caller from their JWT, or refuse."""
    token = _bearer(authorization) or session_cookie.strip()
    if not auth_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Staff access is not configured, so these endpoints are "
                "disabled. Set JWT_SECRET in .env, run the admin seed "
                "script, and restart."
            ),
        )
    if not token:
        raise _unauthorised("Sign in to access the staff dashboard.")
    try:
        claims = decode_token(token)
    except InvalidToken as exc:
        raise _unauthorised(
            "Session is invalid or has expired. Please sign in again."
        ) from exc

    principal = Principal(
        user_id=claims.user_id,
        email=claims.email,
        role=claims.role,
        hotel_id=claims.hotel_id,
        method="jwt",
    )
    request.state.principal = principal
    return principal


def require_platform_admin(
    principal: Principal = Depends(require_staff),
) -> Principal:
    """For endpoints that manage accounts or cross every tenant."""
    from app.platform.users import UserRole

    if principal.role != UserRole.platform_admin.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This action requires a platform administrator.",
        )
    return principal


__all__ = [
    "COOKIE_NAME",
    "Principal",
    "SecurityNotConfigured",
    "require_platform_admin",
    "require_staff",
]
