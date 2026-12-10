"""
Pydantic request/response schemas for the platform API.

The setup form submits the whole property in one payload — profile, room
types and policies together — so these nest rather than exposing three
separate resources. A resort saved with rooms but no policies isn't a
state worth supporting.
"""
from __future__ import annotations

import re

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.platform.models import PolicyCategory
from app.platform.users import UserRole


_HOST = re.compile(r"^(\*\.)?[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*(?::\d{1,5})?$")


def normalise_embed_domain(value: str) -> str:
    """One allowed embedding site, as a CSP frame-ancestors host-source.

    Accepts what a hotel owner is likely to paste - "rupakot.com",
    "https://www.rupakot.com/rooms/", "*.rupakot.com" - and keeps only the
    scheme and host. STRICT on purpose: the result is written into a
    Content-Security-Policy header, so anything that could end the
    directive (";", quotes, spaces, a bare "*") is rejected, never escaped.
    """
    raw = value.strip().lower()
    scheme = ""
    if "://" in raw:
        scheme, _, raw = raw.partition("://")
        if scheme not in ("http", "https"):
            raise ValueError(f"{value!r}: only http and https sites can embed the chat")
        scheme += "://"
    host = raw.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if not _HOST.fullmatch(host) or "." not in host.lstrip("*."):
        raise ValueError(
            f"{value!r} is not a website address. Use a form like "
            f"www.yourhotel.com or *.yourhotel.com"
        )
    return scheme + host


class RoomTypeIn(BaseModel):
    #: Present when the form is editing a row that already exists. The save
    #: is an upsert keyed on this, so a room type keeps its primary key
    #: across edits - see _apply_children in api/routes.py for why that
    #: matters. None means "this is a new row".
    id: int | None = None
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None
    base_rate: Decimal = Field(ge=0, max_digits=10, decimal_places=2)
    max_occupancy: int = Field(ge=1, le=99, default=2)
    #: How many rooms of this type. Optional.
    room_count: int | None = Field(default=None, ge=1, le=999)
    amenities: list[str] = Field(default_factory=list)

    @field_validator("amenities")
    @classmethod
    def _clean_amenities(cls, v: list[str]) -> list[str]:
        return [a.strip() for a in v if a and a.strip()]


class RoomTypeOut(RoomTypeIn):
    model_config = ConfigDict(from_attributes=True)

    # Narrows the optional `id` above: a persisted row always has one.
    id: int


class PolicyIn(BaseModel):
    #: As RoomTypeIn.id - None for a new policy, set when editing one.
    id: int | None = None
    category: PolicyCategory
    content_text: str = Field(min_length=1)


class PolicyOut(PolicyIn):
    model_config = ConfigDict(from_attributes=True)

    id: int
    updated_at: datetime


class HotelIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    city: str | None = Field(default=None, max_length=120)
    address: str | None = None
    phone: str | None = Field(default=None, max_length=40)
    whatsapp_number: str | None = Field(default=None, max_length=40)
    currency: str = Field(default="NPR", min_length=3, max_length=3)
    timezone: str = Field(default="Asia/Kathmandu", max_length=64)
    # Front desk hours [start, end), whole hours in the hotel's timezone.
    business_hours_start: int = Field(default=9, ge=0, le=23)
    business_hours_end: int = Field(default=18, ge=1, le=24)
    room_types: list[RoomTypeIn] = Field(default_factory=list)
    policies: list[PolicyIn] = Field(default_factory=list)

    embed_domains: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("embed_domains")
    @classmethod
    def _clean_embed_domains(cls, v: list[str]) -> list[str]:
        cleaned = [normalise_embed_domain(d) for d in v if d and d.strip()]
        return list(dict.fromkeys(cleaned))  # dedupe, keep order

    @field_validator("currency")
    @classmethod
    def _upper_currency(cls, v: str) -> str:
        return v.upper()

    @model_validator(mode="after")
    def _hours_in_order(self):
        # Same-day hours only: "after hours" is start <= hour < end. An
        # overnight desk would need different counting, so refuse it rather
        # than count it wrongly.
        if self.business_hours_end <= self.business_hours_start:
            raise ValueError("Front desk hours: closing must be after opening.")
        return self


class HotelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str | None
    city: str | None
    address: str | None
    phone: str | None
    whatsapp_number: str | None
    currency: str
    timezone: str
    business_hours_start: int = 9
    business_hours_end: int = 18
    embed_domains: list[str]
    #: Days a closed transcript is kept; None keeps it. Read-only here:
    #: set it with PUT /platform/hotels/{id}/retention.
    transcript_retention_days: int | None = None
    #: Per-hotel ceilings; None = the deployment's default. Read-only here.
    daily_message_limit: int | None = None
    monthly_ai_cost_limit: float | None = None
    created_at: datetime
    room_types: list[RoomTypeOut]
    policies: list[PolicyOut]


class HotelSummary(BaseModel):
    """Listing shape — no nested children, so the list endpoint stays cheap."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    city: str | None
    created_at: datetime


# --- staff accounts ------------------------------------------------------


def normalise_email(value: str) -> str:
    """Lower-case and strip, everywhere an email is stored or looked up.

    Without this, "Admin@Rupakot.com" registers as a second account that
    the login form can never reach, because the form sends what the user
    typed and the unique index is case-sensitive.
    """
    return (value or "").strip().lower()


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)

    @field_validator("email")
    @classmethod
    def _normalise(cls, v: str) -> str:
        return normalise_email(v)


class UserOut(BaseModel):
    """Safe to return. Deliberately has no hashed_password field at all,
    rather than one that something later forgets to exclude."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    full_name: str | None
    role: UserRole
    hotel_id: int | None
    is_active: bool
    last_login_at: datetime | None


class LoginOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime
    user: UserOut


class SessionOut(BaseModel):
    """What GET /api/auth/me returns: the caller as the server sees them."""

    authenticated: bool
    method: str
    user: UserOut | None = None
    hotel_id: int | None = None
    role: str = ""


class RetentionIn(BaseModel):
    """How long closed transcripts are kept. None = keep them.

    At least a week, so a typo cannot wipe last night's conversations
    before anyone has read them; at most ten years."""

    transcript_retention_days: int | None = Field(ge=7, le=3650)


class LimitsIn(BaseModel):
    """A hotel's own ceilings. None = the deployment's default."""

    daily_message_limit: int | None = Field(default=None, ge=1, le=1_000_000)
    monthly_ai_cost_limit: float | None = Field(default=None, ge=0, le=1_000_000)
