"""Request/response schemas for the receptionist module."""
from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.receptionist.services.conversation import ChatIntent
from conversa.rag.models import KnowledgeSourceType
from conversa.dialog.models import Channel, ConversationResolution, ConversationStatus, Sender
from app.modules.receptionist.models import InquiryStatus


#: Documents of this type are generated from /setup (policies, room types,
#: the rate overview) and rebuilt wholesale on every setup save - see
#: rag/sync.py. A hand-written one would be silently deleted by the next
#: save, so the knowledge API neither creates nor edits them.
SETUP_MANAGED = KnowledgeSourceType.policy


def _not_setup_managed(v: KnowledgeSourceType) -> KnowledgeSourceType:
    if v is SETUP_MANAGED:
        raise ValueError(
            "Policies and room rates are edited in Setup, which keeps them "
            "in the knowledge base automatically. Use faq, amenity or "
            "upload for anything else."
        )
    return v


class DocumentIn(BaseModel):
    hotel_id: int
    title: str = Field(min_length=1, max_length=200)
    raw_content: str = Field(min_length=1)
    source_type: KnowledgeSourceType = KnowledgeSourceType.upload

    _check_type = field_validator("source_type")(_not_setup_managed)


class DocumentUpdateIn(BaseModel):
    """A full replacement - the editor always sends every field."""

    hotel_id: int
    title: str = Field(min_length=1, max_length=200)
    raw_content: str = Field(min_length=1)
    source_type: KnowledgeSourceType = KnowledgeSourceType.upload

    _check_type = field_validator("source_type")(_not_setup_managed)


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    hotel_id: int
    title: str
    source_type: KnowledgeSourceType
    created_at: datetime
    chunk_count: int
    # True for documents generated from /setup. The editor shows them
    # read-only with a link to Setup, because that is where they change.
    managed_by_setup: bool = False


class DocumentDetailOut(DocumentOut):
    raw_content: str


class IngestOut(BaseModel):
    document_id: int
    title: str
    chunks_created: int
    # Advisory: content the assistant may not be able to answer from.
    warnings: list[dict] = Field(default_factory=list)


class SyncPoliciesIn(BaseModel):
    hotel_id: int


class SyncPoliciesOut(BaseModel):
    documents: list[IngestOut]
    total_chunks: int


class SearchIn(BaseModel):
    hotel_id: int
    query: str = Field(min_length=1)
    limit: int = Field(default=5, ge=1, le=20)
    min_score: float | None = Field(default=None, ge=-1.0, le=1.0)


class SearchHit(BaseModel):
    chunk_id: int
    document_id: int
    document_title: str
    source_type: str
    chunk_text: str
    score: float
    token_count: int
    # The two halves behind `score`. Exposed because this endpoint exists
    # to explain a wrong answer, and "the vector missed it and lexical
    # carried it" is not recoverable from the combined number alone.
    vector_score: float = 0.0
    lexical_score: float = 0.0


class SearchOut(BaseModel):
    query: str
    hotel_id: int
    embedding: dict
    hits: list[SearchHit]


class AssistIn(BaseModel):
    hotel_id: int
    query: str = Field(min_length=1, max_length=1000)


class AssistOut(BaseModel):
    """Staff assist: passages that answer the question, plus setup facts."""

    query: str
    # The English actually searched (a Nepali question is translated or
    # glossed first, as the chat does).
    searched: str
    language: str
    hits: list[SearchHit]
    rooms: list[dict]
    policies: list[dict]
    currency: str


# --- chat (Slice C) -----------------------------------------------------


class ChatIn(BaseModel):
    hotel_id: int
    message: str = Field(min_length=1, max_length=4000)
    # Omit to start a new conversation; pass it back to continue one.
    conversation_id: int | None = None
    channel: Channel = Channel.website


class CitationOut(BaseModel):
    chunk_id: int
    document_id: int
    document_title: str
    score: float


class ChatOut(BaseModel):
    conversation_id: int
    reply: str
    # What kind of turn this was. `grounded` is kept for compatibility and
    # is true only for intent == "answer".
    intent: ChatIntent
    # Detected language of the guest message: en | ne_romanized |
    # ne_devanagari.
    language: str
    grounded: bool
    citations: list[CitationOut]
    provider: str
    model: str
    latency_ms: int
    top_score: float | None
    # The English text actually searched, when the question was translated.
    # Surfaced so a bad answer can be traced to a bad translation.
    search_text: str | None = None
    # Set when a booking request had every required slot and was saved.
    booking_inquiry_id: int | None = None
    # So the widget can reflect an escalation triggered from chat rather
    # than only from the "Talk to a person" button.
    conversation_status: ConversationStatus
    # Present only when this turn STARTED the conversation. The widget must
    # keep it and send it back as X-Conversation-Token; it is not stored
    # server-side in a recoverable form and is never returned again.
    conversation_token: str | None = None


class AttachmentOut(BaseModel):
    """A photo, voice note, video or document the guest sent. Staff only."""

    id: int
    kind: str
    mime_type: str | None
    filename: str | None
    size_bytes: int | None
    # pending (not downloaded yet), stored, failed, too_large.
    status: str
    error: str | None
    # Where to fetch it (staff session required), once stored.
    url: str | None


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sender: Sender
    content: str
    language_detected: str | None
    created_at: datetime
    # Our messages on a push channel (WhatsApp): pending, sent, delivered,
    # read or failed, and why it failed. Staff only; always null for the
    # guest, and on the web widget, which fetches its own messages.
    delivery_status: str | None = None
    delivery_error: str | None = None
    attachment: AttachmentOut | None = None


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    hotel_id: int
    channel: Channel
    status: ConversationStatus
    started_at: datetime
    resolved_at: datetime | None
    messages: list[MessageOut]
    # Who has taken this conversation over, if anyone: the AI is silent
    # while this is set. The guest sees only a first name ("Maya"), so the
    # widget can say who joined; staff also get the user id.
    handled_by: str | None = None
    handled_by_user_id: int | None = None
    taken_over_at: datetime | None = None
    resolution: str | None = None
    #: Set when the hotel's retention setting removed the transcript, so
    #: an empty conversation can say why it is empty.
    transcript_purged_at: datetime | None = None


class RequestHumanIn(BaseModel):
    hotel_id: int


# --- booking inquiries (Slice E) ----------------------------------------


class BookingInquiryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    conversation_id: int
    hotel_id: int
    # Null on an incomplete inquiry; `missing` names which.
    check_in_date: date | None
    check_out_date: date | None
    guest_count: int | None
    room_type_preference: str | None
    complete: bool = True
    missing: list[str] = []
    status: InquiryStatus
    raw_request: str | None
    created_at: datetime


# --- staff dashboard (Slice G) ------------------------------------------


class MetricsOut(BaseModel):
    conversations_total: int
    escalated: int
    resolved: int
    inquiries_new: int
    # New inquiries still missing a detail; not in inquiries_new.
    inquiries_partial: int = 0
    needs_you: int = 0
    waiting_on_guest: int = 0
    done: int = 0
    overdue: int = 0


class DayCountOut(BaseModel):
    day: date
    conversations: int


class RefusedQuestionOut(BaseModel):
    question: str
    times: int
    last_asked: datetime


class AnalyticsOut(BaseModel):
    """US-9. Rates are null when there are no conversations, never 0%."""

    days: int
    conversations: int
    escalated: int
    handled_without_staff: int
    escalation_rate: float | None
    resolution_rate: float | None
    volume: list[DayCountOut]
    cost_total: float | None
    cost_per_conversation: float | None
    ai_calls: int
    ai_calls_unpriced: int
    refusals: int
    refused_questions: list[RefusedQuestionOut]
    # Capture: enquiries a small hotel would otherwise have missed.
    enquiries: int = 0
    after_hours: int = 0
    bookings: int = 0
    bookings_partial: int = 0
    fast_replies: int = 0
    fast_reply_rate: float | None = None
    business_hours: str = "09:00-18:00"
    # Reply times in seconds: the AI and people measured separately. See
    # services/analytics.py for exactly what starts and stops each clock.
    ai_reply_median_s: float | None = None
    ai_replies_timed: int = 0
    staff_reply_median_s: float | None = None
    staff_replies_timed: int = 0
    staff_waits_open: int = 0
    replies_untimed: int = 0
    # Closed by silence (services/expiry.py); see services/analytics.py.
    staff_waits_missed: int = 0
    closed_no_reply: int = 0
    closed_unanswered: int = 0


class AuditEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    actor_email: str
    action: str
    target_table: str
    target_id: int | None
    ip: str | None
    created_at: datetime
    #: For a change to the hotel's setup: {"label": ..., "changes":
    #: {field: [before, after]}}. None for a read.
    detail: dict | None = None


class ConversationSummaryOut(BaseModel):
    id: int
    status: ConversationStatus
    channel: str
    started_at: datetime
    resolved_at: datetime | None
    message_count: int
    last_message_at: datetime | None
    last_message_preview: str | None
    # Escalated with the guest speaking last: nobody has replied yet.
    awaiting_staff: bool
    # Why it was escalated (US-4). None means the guest asked outright.
    escalation_trigger: str | None = None
    escalation_reason: str | None = None
    # needs_you | waiting_on_guest | done
    queue: str = "done"
    resolution: str | None = None
    handled_by_user_id: int | None = None
    # A guest has waited days for a person (services/staff.py).
    overdue: bool = False


class ConversationStatusIn(BaseModel):
    hotel_id: int
    status: ConversationStatus
    # Required when status is "resolved": answered | booked | lost | spam.
    resolution: ConversationResolution | None = None


class StaffMessageIn(BaseModel):
    hotel_id: int
    content: str = Field(min_length=1, max_length=4000)


class InquiryStatusIn(BaseModel):
    hotel_id: int
    status: InquiryStatus


class KnowledgeIssue(BaseModel):
    source: str  # policy | document
    source_id: int
    title: str
    severity: str
    code: str
    message: str
    excerpt: str


class KnowledgeHealthOut(BaseModel):
    hotel_id: int
    documents_checked: int
    policies_checked: int
    issues: list[KnowledgeIssue]


class UsageOut(BaseModel):
    """Where a hotel stands against its ceilings (services/usage.py)."""

    guest_messages_24h: int
    daily_message_limit: int
    ai_cost_this_month: float
    monthly_ai_cost_limit: float | None
    month_started: datetime
    #: True when the cost ceiling is reached: guests are being answered
    #: without a model until the month turns. `reason` says so in words.
    models_suspended: bool
    reason: str | None = None


class DegradationOut(BaseModel):
    """Whether recent turns ran on rules because a model call failed."""

    degraded: bool
    window_minutes: int
    events: int
    last_at: datetime | None
    providers: list[str]
    by_purpose: dict[str, int]
