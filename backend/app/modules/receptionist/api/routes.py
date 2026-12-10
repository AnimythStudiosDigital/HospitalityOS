"""
Receptionist module routes.

Three kinds of caller, three gates:

  * knowledge base (/knowledge/*): staff of the hotel named in the request.
    The knowledge base is what the assistant tells guests, so writing to it
    is as sensitive as writing to /setup (R1).
  * guest chat (/chat, /conversations/{id}): public, but a conversation is
    reachable only with the random token issued when it started. Numeric
    ids are sequential, so an id alone must disclose nothing (R2).
  * staff dashboard (/staff/*): staff JWT, tenant-scoped.

Tenant mismatches are 404s, never 403s, so no route here confirms that
another property's hotel, document or conversation exists (NFR-3).
"""
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from conversa.core import model_router
from conversa.core.config import settings
from app.core.ratelimit import Rule, client_ip, enforce
from app.platform import audit
from app.core.auth import Principal, require_staff
from conversa.core.db import get_db
from app.modules.receptionist import schemas
from conversa.rag.models import KnowledgeChunk, KnowledgeDocument
from app.modules.receptionist.models import BookingInquiry
from conversa.rag import ingest
from conversa.rag import quality, retrieval
from app.modules.receptionist.rag import sync
from conversa.dialog import access
from conversa.dialog.models import Channel, ConversationStatus, Sender
from app.modules.receptionist.models import InquiryStatus
from app.modules.receptionist.channels import service as channels
from app.modules.receptionist.channels.web import WebAdapter
from app.modules.receptionist.services import conversation as convo
from app.modules.receptionist.services import export
from app.modules.receptionist.services import staff as staff_svc
from app.modules.receptionist.services import usage

router = APIRouter(prefix="/receptionist", tags=["receptionist"])


@router.get("/status")
async def status_():
    """Confirms the receptionist module is mounted into the platform app."""
    return {"module": "receptionist", "status": "ok"}


async def scoped_hotel_id(
    hotel_id: int = Query(...),
    principal: Principal = Depends(require_staff),
) -> int:
    """`hotel_id` from the query string, checked against the caller's tenant.

    The caller's JWT pins them to one hotel; a mismatch 404s rather than
    403s so the dashboard cannot be used to enumerate other properties
    (NFR-3).
    """
    principal.assert_may_access(hotel_id)
    return hotel_id


async def _require_hotel(db: AsyncSession, hotel_id: int) -> None:
    if not await sync.hotel_exists(db, hotel_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Hotel {hotel_id} not found",
        )


@router.post(
    "/knowledge/documents",
    response_model=schemas.IngestOut,
    status_code=status.HTTP_201_CREATED,
)
async def ingest_document(
    payload: schemas.DocumentIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    """Chunk, embed and store a piece of text (FAQ, restaurant info, ...)."""
    principal.assert_may_access(payload.hotel_id)
    await _require_hotel(db, payload.hotel_id)
    try:
        result = await ingest.ingest_text(
            db,
            hotel_id=payload.hotel_id,
            title=payload.title,
            raw_content=payload.raw_content,
            source_type=payload.source_type,
        )
    except (ValueError, model_router.EmbeddingError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    await db.commit()
    return schemas.IngestOut(**result.__dict__)


@router.get("/knowledge/documents", response_model=list[schemas.DocumentOut])
async def list_documents(
    hotel_id: int = Depends(scoped_hotel_id), db: AsyncSession = Depends(get_db)
):
    chunk_count = (
        select(
            KnowledgeChunk.knowledge_document_id.label("doc_id"),
            func.count(KnowledgeChunk.id).label("n"),
        )
        .group_by(KnowledgeChunk.knowledge_document_id)
        .subquery()
    )
    stmt = (
        select(KnowledgeDocument, func.coalesce(chunk_count.c.n, 0))
        .outerjoin(chunk_count, chunk_count.c.doc_id == KnowledgeDocument.id)
        .where(KnowledgeDocument.hotel_id == hotel_id)
        .order_by(KnowledgeDocument.id)
    )
    rows = (await db.execute(stmt)).all()
    return [
        schemas.DocumentOut(
            id=doc.id,
            hotel_id=doc.hotel_id,
            title=doc.title,
            source_type=doc.source_type,
            created_at=doc.created_at,
            chunk_count=n,
            managed_by_setup=doc.source_type is schemas.SETUP_MANAGED,
        )
        for doc, n in rows
    ]


async def _staff_document(
    db: AsyncSession, document_id: int, principal: Principal
) -> KnowledgeDocument:
    """A document the caller may see, or 404 - another property's document
    is reported exactly like a missing one."""
    doc = await db.get(KnowledgeDocument, document_id)
    if doc is None or not principal.may_access(doc.hotel_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id} not found",
        )
    return doc


def _refuse_setup_managed(doc: KnowledgeDocument, action: str) -> None:
    if doc.source_type is schemas.SETUP_MANAGED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"{doc.title!r} is generated from Setup and is rebuilt every "
                f"time Setup is saved. {action} it there instead."
            ),
        )


@router.get(
    "/knowledge/documents/{document_id}",
    response_model=schemas.DocumentDetailOut,
)
async def get_document(
    document_id: int,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    """One document with its full text, for the editor."""
    doc = await _staff_document(db, document_id, principal)
    n = (
        await db.execute(
            select(func.count(KnowledgeChunk.id)).where(
                KnowledgeChunk.knowledge_document_id == doc.id
            )
        )
    ).scalar_one()
    return schemas.DocumentDetailOut(
        id=doc.id,
        hotel_id=doc.hotel_id,
        title=doc.title,
        source_type=doc.source_type,
        created_at=doc.created_at,
        chunk_count=n,
        managed_by_setup=doc.source_type is schemas.SETUP_MANAGED,
        raw_content=doc.raw_content,
    )


@router.put(
    "/knowledge/documents/{document_id}", response_model=schemas.IngestOut
)
async def update_document(
    document_id: int,
    payload: schemas.DocumentUpdateIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    """Replace a document's text and re-embed it, keeping its id (US-6).

    Guests are answered from the new wording as soon as this returns; the
    old chunks are gone in the same transaction.
    """
    doc = await _staff_document(db, document_id, principal)
    if doc.hotel_id != payload.hotel_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id} not found",
        )
    _refuse_setup_managed(doc, "Edit")
    try:
        result = await ingest.replace_text(
            db,
            doc,
            title=payload.title,
            raw_content=payload.raw_content,
            source_type=payload.source_type,
        )
    except (ValueError, model_router.EmbeddingError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    await db.commit()
    return schemas.IngestOut(**result.__dict__)


@router.delete(
    "/knowledge/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_document(
    document_id: int,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    doc = await _staff_document(db, document_id, principal)
    _refuse_setup_managed(doc, "Remove")
    await db.delete(doc)
    await db.commit()


@router.post("/knowledge/sync-policies", response_model=schemas.SyncPoliciesOut)
async def sync_policies(
    payload: schemas.SyncPoliciesIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    """Ingest the hotel's saved setup data (Slice A) into the knowledge base.

    Policies AND room types. The path keeps its name so existing callers
    and scripts do not break, but it has always replaced the whole synced
    set rather than only policies.
    """
    principal.assert_may_access(payload.hotel_id)
    await _require_hotel(db, payload.hotel_id)
    try:
        results = await sync.sync_hotel_setup(db, hotel_id=payload.hotel_id)
    except (ValueError, model_router.EmbeddingError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    await db.commit()
    docs = [schemas.IngestOut(**r.__dict__) for r in results]
    return schemas.SyncPoliciesOut(
        documents=docs, total_chunks=sum(d.chunks_created for d in docs)
    )


@router.post("/knowledge/search", response_model=schemas.SearchOut)
async def search_knowledge(
    payload: schemas.SearchIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    """Retrieval check: ask a question, see which chunks come back and how close.

    This is the pre-chat verification surface - it returns similarity scores
    and the source document for every hit so a wrong answer can be traced to
    the chunk that caused it (NFR-7). Staff-only: it returns raw chunk
    text, which is the whole knowledge base to anyone who asks enough.
    """
    principal.assert_may_access(payload.hotel_id)
    await _require_hotel(db, payload.hotel_id)
    try:
        hits = await retrieval.search(
            db,
            hotel_id=payload.hotel_id,
            query=payload.query,
            limit=payload.limit,
            min_score=payload.min_score,
        )
    except model_router.EmbeddingError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    return schemas.SearchOut(
        query=payload.query,
        hotel_id=payload.hotel_id,
        embedding=model_router.describe(),
        hits=[schemas.SearchHit(**h.__dict__) for h in hits],
    )


# --- embedding (who may frame the guest chat) -------------------------


def frame_ancestors(domains: list[str]) -> str:
    """The CSP frame-ancestors value for a hotel's widget.

    No list means any site, as before the allowlist existed. A list means
    those sites plus our own origin ('self'), so the staff dashboard's
    "open the chat on its own page" link still works.
    """
    return "'self' " + " ".join(domains) if domains else "*"


@router.get("/hotels/{hotel_id}/public")
async def hotel_public(hotel_id: int, db: AsyncSession = Depends(get_db)):
    """What the guest widget shows about a hotel: its name, nothing else.

    Public by design - it is the name on the hotel's own sign. Everything
    else about a property stays behind the staff gate.
    """
    from app.platform.models import Hotel

    hotel = await db.get(Hotel, hotel_id)
    if hotel is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hotel not found")
    return {"id": hotel.id, "name": hotel.name}


@router.get("/embed-policy/{hotel_id}")
async def embed_policy(hotel_id: int, db: AsyncSession = Depends(get_db)):
    """Which sites may show this hotel's chat. Public: the frontend
    middleware asks before serving /widget, and the answer is a response
    header anyone can read anyway. Unknown hotels get 'none' - there is no
    chat to embed, and nothing confirms the id exists."""
    from app.platform.models import Hotel

    hotel = await db.get(Hotel, hotel_id)
    domains = list(hotel.embed_domains or []) if hotel else None
    return {
        "hotel_id": hotel_id,
        "frame_ancestors": "'none'" if domains is None else frame_ancestors(domains),
    }


# --- chat (Slice C) -----------------------------------------------------


async def _guest_conversation(
    db: AsyncSession, conversation_id: int, hotel_id: int, token: str
):
    """The conversation, if the caller holds its access token - else 404.

    Every failure looks the same: wrong hotel, wrong token, no token, or a
    conversation from before tokens existed. Distinguishing them would tell
    a caller which ids are real, which is the leak this closes (R2).
    """
    conv = await convo.get_conversation(db, conversation_id, hotel_id=hotel_id)
    if conv is None or not access.token_matches(token, conv.access_token_hash):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Conversation {conversation_id} not found",
        )
    return conv


ConversationToken = Header(default="", alias=access.TOKEN_HEADER)
_WEB = WebAdapter()


@router.post("/chat", response_model=schemas.ChatOut)
async def chat(
    payload: schemas.ChatIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    conversation_token: str = ConversationToken,
):
    """Send one guest message and get a knowledge-grounded reply.

    Retrieval runs first and a similarity floor is applied before any model
    is called, so an unanswerable question never reaches a generator. When
    `grounded` is false the reply is a fixed refusal and no model ran.

    Starting a conversation returns `conversation_token`, once. Continuing
    one requires it in the X-Conversation-Token header - otherwise anyone
    could write into, and read the replies of, a stranger's conversation.

    Rate limited (429 with Retry-After) per visitor IP, per hotel and per
    conversation - see conversa/core/config.py for the numbers and why.
    The per-conversation rule is counted only after the token checks out,
    so nobody can use up a stranger's allowance by naming their id.
    """
    ip = client_ip(request)
    await enforce(
        Rule("chat-ip-1m", ip, settings.chat_per_ip_per_minute, 60),
        Rule("chat-ip-1h", ip, settings.chat_per_ip_per_hour, 3600),
        Rule("chat-hotel-1h", str(payload.hotel_id),
             settings.chat_per_hotel_per_hour, 3600),
        Rule("chat-hotel-1d", str(payload.hotel_id),
             await usage.message_limit(db, payload.hotel_id), 86400),
    )
    if payload.conversation_id is not None:
        await _guest_conversation(
            db, payload.conversation_id, payload.hotel_id, conversation_token
        )
        await enforce(
            Rule("chat-conv-1m", str(payload.conversation_id),
                 settings.chat_per_conversation_per_minute, 60),
        )
    if payload.channel is not Channel.website:
        # This route IS the web channel. Other channels arrive through their
        # own webhooks, where the guest is proved by the channel itself.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="This endpoint is the website chat only.",
        )
    inbound = _WEB.normalise(
        hotel_id=payload.hotel_id, text=payload.message,
        conversation_id=payload.conversation_id,
    )
    try:
        turn = await channels.receive(db, inbound)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except (model_router.ChatError, model_router.EmbeddingError) as exc:
        # The turn is not persisted if generation failed; the guest sees a
        # real error rather than a blank bubble.
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc

    await db.commit()
    conversation = await convo.get_conversation(
        db, turn.conversation_id, hotel_id=payload.hotel_id
    )
    conversation_status = conversation.status
    return schemas.ChatOut(
        conversation_id=turn.conversation_id,
        reply=turn.reply,
        intent=turn.intent,
        language=turn.language,
        grounded=turn.grounded,
        citations=[schemas.CitationOut(**c.__dict__) for c in turn.citations],
        provider=turn.provider,
        model=turn.model,
        latency_ms=turn.latency_ms,
        top_score=turn.top_score,
        search_text=turn.search_text,
        booking_inquiry_id=turn.booking_inquiry_id,
        conversation_status=conversation_status,
        conversation_token=turn.conversation_token,
    )


async def _attachments(db: AsyncSession, hotel_id: int, messages) -> dict:
    """message id -> AttachmentOut, for the guest messages that have one."""
    from conversa.dialog.models import ChannelMedia

    ids = [m.id for m in messages if m.sender is Sender.guest]
    if not ids:
        return {}
    rows = (
        await db.execute(select(ChannelMedia).where(ChannelMedia.message_id.in_(ids)))
    ).scalars()
    return {
        r.message_id: schemas.AttachmentOut(
            id=r.id, kind=r.kind, mime_type=r.mime_type, filename=r.filename,
            size_bytes=r.size_bytes, status=r.status, error=r.error,
            url=(f"/api/receptionist/staff/attachments/{r.id}?hotel_id={hotel_id}"
                 if r.status == "stored" else None),
        )
        for r in rows
    }


async def _conversation_out(db: AsyncSession, conv, messages, *, staff: bool) -> schemas.ConversationOut:
    """One conversation, for staff or for the guest holding its token.

    Includes who has taken it over. The guest gets a first name only - the
    widget says "Maya from reception has joined" - never an email or id.
    """
    from app.platform.users import User

    handled_by = None
    if conv.taken_over_by_user_id is not None:
        user = await db.get(User, conv.taken_over_by_user_id)
        if user is not None:
            handled_by = (user.full_name or "").split()[0] if user.full_name else "Reception"
    attachments = await _attachments(db, conv.hotel_id, messages) if staff else {}
    return schemas.ConversationOut(
        id=conv.id,
        hotel_id=conv.hotel_id,
        channel=conv.channel,
        status=conv.status,
        started_at=conv.started_at,
        resolved_at=conv.resolved_at,
        messages=[
            schemas.MessageOut.model_validate(m).model_copy(
                update={"attachment": attachments.get(m.id)}
            ) if staff
            else schemas.MessageOut.model_validate(m).model_copy(
                update={"delivery_status": None, "delivery_error": None}
            )
            for m in messages
        ],
        handled_by=handled_by,
        handled_by_user_id=conv.taken_over_by_user_id if staff else None,
        taken_over_at=conv.taken_over_at,
        transcript_purged_at=conv.transcript_purged_at,
        resolution=conv.resolution if staff else None,
    )


@router.get(
    "/conversations/{conversation_id}", response_model=schemas.ConversationOut
)
async def get_conversation(
    conversation_id: int,
    # NOT scoped_hotel_id: the guest widget polls this for staff replies
    # and has no session. It proves itself with the conversation's token.
    hotel_id: int = Query(...),
    db: AsyncSession = Depends(get_db),
    conversation_token: str = ConversationToken,
):
    """Full transcript, for the guest holding this conversation's token."""
    conv = await _guest_conversation(
        db, conversation_id, hotel_id, conversation_token
    )
    messages = await convo.get_messages(db, conversation_id)
    return await _conversation_out(db, conv, messages, staff=False)


@router.post(
    "/conversations/{conversation_id}/request-human",
    response_model=schemas.ConversationOut,
)
async def request_human(
    conversation_id: int,
    payload: schemas.RequestHumanIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    conversation_token: str = ConversationToken,
):
    """Guest asks for a person. Flips status to escalated (Slice G picks it up).

    Limited per IP: each call pins a conversation to the top of the staff
    queue, so a loop of them would bury real guests.
    """
    await enforce(
        Rule("human-ip-10m", client_ip(request),
             settings.human_requests_per_ip_per_10min, 600),
    )
    await _guest_conversation(
        db, conversation_id, payload.hotel_id, conversation_token
    )
    try:
        conv = await convo.request_human(
            db, conversation_id=conversation_id, hotel_id=payload.hotel_id
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    await db.commit()
    messages = await convo.get_messages(db, conversation_id)
    return await _conversation_out(db, conv, messages, staff=False)


# --- booking inquiries (Slice E) ----------------------------------------


# --- staff dashboard (Slice G) ------------------------------------------
#
# Everything below requires a staff session. These endpoints expose complete
# guest transcripts and the booking pipeline, so they are gated even though
# the guest-facing chat is not. See app/core/auth.py for what that gate is
# and, importantly, what it is not.

staff_router = APIRouter(
    prefix="/receptionist/staff",
    tags=["staff"],
    dependencies=[Depends(require_staff)],
)


@staff_router.get("/metrics", response_model=schemas.MetricsOut)
async def staff_metrics(
    hotel_id: int = Depends(scoped_hotel_id), db: AsyncSession = Depends(get_db)
):
    result = await staff_svc.metrics(db, hotel_id=hotel_id)
    return schemas.MetricsOut(**result.__dict__)


@staff_router.get("/analytics", response_model=schemas.AnalyticsOut)
async def staff_analytics(
    hotel_id: int = Depends(scoped_hotel_id),
    days: int = Query(default=30, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
):
    """US-9: volume, escalation and resolution rates, cost, and the
    questions the assistant could not answer."""
    from dataclasses import asdict

    from app.modules.receptionist.services import analytics as analytics_svc

    return schemas.AnalyticsOut(**asdict(await analytics_svc.analytics(db, hotel_id=hotel_id, days=days)))


@staff_router.get(
    "/conversations", response_model=list[schemas.ConversationSummaryOut]
)
async def staff_list_conversations(
    hotel_id: int = Depends(scoped_hotel_id),
    status_filter: ConversationStatus | None = Query(default=None, alias="status"),
    queue: str | None = Query(default=None, pattern="^(needs_you|waiting_on_guest|done)$"),
    db: AsyncSession = Depends(get_db),
):
    """Queue view: needs_you | waiting_on_guest | done. Escalated first."""
    rows = await staff_svc.list_conversations(
        db, hotel_id=hotel_id, status=status_filter, queue=queue
    )
    return [schemas.ConversationSummaryOut(**r.__dict__) for r in rows]


@staff_router.get(
    "/conversations/{conversation_id}", response_model=schemas.ConversationOut
)
async def staff_get_conversation(
    conversation_id: int,
    request: Request,
    hotel_id: int = Depends(scoped_hotel_id),
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    """The full transcript, for staff.

    Separate from the guest route on purpose: that one now demands the
    guest's own conversation token, which staff never hold. Staff are
    authorised by their session and scoped to their property instead.
    """
    conversation = await convo.get_conversation(
        db, conversation_id, hotel_id=hotel_id
    )
    if conversation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Conversation {conversation_id} not found",
        )
    messages = await convo.get_messages(db, conversation_id)
    # Who read this guest's conversation (audit_logs). Deduped per person
    # per 15 minutes, because this page polls every 5 seconds.
    if await audit.record(
        db, principal=principal, hotel_id=hotel_id, action="transcript.view",
        target_table="conversations", target_id=conversation_id, request=request,
    ):
        await db.commit()
    return await _conversation_out(db, conversation, messages, staff=True)


#: Shown in the browser. Everything else is downloaded, never rendered: a
#: guest can send any file, and an HTML or SVG "document" opened on our
#: origin would run script with the staff member's session.
_INLINE_TYPES = {
    "image/jpeg", "image/png", "image/webp",
    "audio/ogg", "audio/mpeg", "audio/aac", "audio/mp4", "audio/amr",
    "video/mp4", "video/3gpp",
}


@staff_router.get("/attachments/{attachment_id}")
async def staff_get_attachment(
    attachment_id: int,
    request: Request,
    hotel_id: int = Depends(scoped_hotel_id),
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    """A photo, voice note or document a guest sent, for staff of the hotel
    it was sent to. Viewing it is audited, like opening the transcript."""
    from sqlalchemy.orm import undefer

    from conversa.dialog.models import ChannelMedia

    media = (
        await db.execute(
            select(ChannelMedia).options(undefer(ChannelMedia.content)).where(
                ChannelMedia.id == attachment_id, ChannelMedia.hotel_id == hotel_id,
                ChannelMedia.status == "stored",
            )
        )
    ).scalar_one_or_none()
    if media is None or media.content is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="Attachment not found")
    if await audit.record(
        db, principal=principal, hotel_id=hotel_id, action="attachment.view",
        target_table="channel_media", target_id=media.id, request=request,
    ):
        await db.commit()
    mime = (media.mime_type or "").split(";")[0].strip().lower()
    inline = mime in _INLINE_TYPES
    name = (media.filename or f"{media.kind}-{media.id}").replace('"', "")
    name = name.encode("ascii", "replace").decode().replace("?", "_")
    return Response(
        content=media.content,
        media_type=media.mime_type if inline else "application/octet-stream",
        headers={
            "Content-Disposition": f'{"inline" if inline else "attachment"}; filename="{name}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, no-store",
        },
    )


@staff_router.post("/assist", response_model=schemas.AssistOut)
async def staff_assist(
    payload: schemas.AssistIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    """The hotel's knowledge for a staff member replying to a guest: the
    passages for the question, and the setup facts. See services/assist.py."""
    from app.modules.receptionist.services import assist as assist_svc

    principal.assert_may_access(payload.hotel_id)
    await _require_hotel(db, payload.hotel_id)
    try:
        a = await assist_svc.assist(db, hotel_id=payload.hotel_id, query=payload.query)
    except model_router.EmbeddingError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return schemas.AssistOut(
        query=a.query, searched=a.searched, language=a.language,
        hits=[schemas.SearchHit(**h.__dict__) for h in a.hits],
        rooms=a.rooms, policies=a.policies, currency=a.currency,
    )


@staff_router.get("/audit", response_model=list[schemas.AuditEntryOut])
async def staff_audit(
    hotel_id: int = Depends(scoped_hotel_id),
    conversation_id: int | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    """Who opened which guest data at this hotel, newest first.
    `conversation_id` narrows it to one transcript."""
    stmt = (
        select(audit.AuditLog)
        .where(audit.AuditLog.hotel_id == hotel_id)
        .order_by(audit.AuditLog.created_at.desc(), audit.AuditLog.id.desc())
        .limit(limit)
    )
    if conversation_id is not None:
        stmt = stmt.where(
            audit.AuditLog.target_table == "conversations",
            audit.AuditLog.target_id == conversation_id,
        )
    return list((await db.execute(stmt)).scalars())


@staff_router.patch(
    "/conversations/{conversation_id}", response_model=schemas.ConversationOut
)
async def staff_set_conversation_status(
    conversation_id: int,
    payload: schemas.ConversationStatusIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    principal.assert_may_access(payload.hotel_id)
    try:
        conversation = await staff_svc.set_conversation_status(
            db,
            conversation_id=conversation_id,
            hotel_id=payload.hotel_id,
            status=payload.status,
            resolution=payload.resolution,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    await db.commit()
    messages = await convo.get_messages(db, conversation_id)
    return await _conversation_out(db, conversation, messages, staff=True)


@staff_router.post(
    "/conversations/{conversation_id}/messages",
    response_model=schemas.ConversationOut,
    status_code=status.HTTP_201_CREATED,
)
async def staff_reply(
    conversation_id: int,
    payload: schemas.StaffMessageIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    """A real person replying in the thread. Does not change the status."""
    principal.assert_may_access(payload.hotel_id)
    try:
        message = await staff_svc.post_staff_message(
            db,
            conversation_id=conversation_id,
            hotel_id=payload.hotel_id,
            content=payload.content,
            user_id=principal.user_id,
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    await channels.mark_pending(db, message)
    await db.commit()
    # On WhatsApp the reply must be sent; the outcome (sent, or why not) is
    # recorded on the message and shown in the transcript below. The web
    # widget fetches it itself.
    await channels.deliver(db, message.id)

    conversation = await convo.get_conversation(
        db, conversation_id, hotel_id=payload.hotel_id
    )
    messages = await convo.get_messages(db, conversation_id)
    return await _conversation_out(db, conversation, messages, staff=True)


@staff_router.post(
    "/conversations/{conversation_id}/take-over",
    response_model=schemas.ConversationOut,
)
async def staff_take_over(
    conversation_id: int,
    payload: schemas.RequestHumanIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    """This staff member handles the conversation; the AI goes silent."""
    principal.assert_may_access(payload.hotel_id)
    if principal.user_id is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Only a signed-in staff member can take over.")
    try:
        conv = await staff_svc.take_over(
            db, conversation_id=conversation_id, hotel_id=payload.hotel_id,
            user_id=principal.user_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    await db.commit()
    messages = await convo.get_messages(db, conversation_id)
    return await _conversation_out(db, conv, messages, staff=True)


@staff_router.post(
    "/conversations/{conversation_id}/hand-back",
    response_model=schemas.ConversationOut,
)
async def staff_hand_back(
    conversation_id: int,
    payload: schemas.RequestHumanIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    """Back to the AI: it answers the guest's next message."""
    principal.assert_may_access(payload.hotel_id)
    try:
        conv = await staff_svc.hand_back(
            db, conversation_id=conversation_id, hotel_id=payload.hotel_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    await db.commit()
    messages = await convo.get_messages(db, conversation_id)
    return await _conversation_out(db, conv, messages, staff=True)


@staff_router.get(
    "/booking-inquiries", response_model=list[schemas.BookingInquiryOut]
)
async def staff_list_inquiries(
    hotel_id: int = Depends(scoped_hotel_id),
    status_filter: InquiryStatus | None = Query(default=None, alias="status"),
    include_partial: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
):
    """Inquiries collected from guest conversations, newest first (US-8).

    Complete ones only unless `include_partial`: the dashboard's table
    expects every inquiry to have dates and a guest count.
    """
    return await staff_svc.list_inquiries(
        db, hotel_id=hotel_id, status=status_filter,
        include_partial=include_partial,
    )


@staff_router.get("/booking-inquiries.csv", response_class=Response)
async def staff_export_inquiries(
    request: Request,
    hotel_id: int = Depends(scoped_hotel_id),
    status_filter: InquiryStatus | None = Query(default=None, alias="status"),
    include_partial: bool = Query(default=True),
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    """Booking inquiries as a spreadsheet (US-8).

    Honours the same status filter as the list endpoint, so "export what I
    am looking at" does what it says rather than silently exporting
    everything.

    Unlike the list, it includes incomplete inquiries by default, with a
    `missing` column: until the dashboard can show them, the export is
    where staff find the guest who gave dates and then went quiet.
    """
    inquiries = await staff_svc.list_inquiries(
        db, hotel_id=hotel_id, status=status_filter,
        include_partial=include_partial, limit=5000,
    )
    body = export.to_csv(inquiries)
    # Every export is recorded: it is guest data leaving the system.
    await audit.record(
        db, principal=principal, hotel_id=hotel_id, action="inquiries.export",
        target_table="booking_inquiries", target_id=None, request=request,
        dedupe=False,
    )
    await db.commit()

    return Response(
        # utf-8-sig, not utf-8: without the BOM, Excel on Windows renders
        # Devanagari in the guest's own words as mojibake, and Windows
        # Excel is exactly where these files are opened.
        content=body.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition":
                f'attachment; filename="{export.filename(hotel_id)}"',
            # The browser fetch reads this to name the download; without it
            # a cross-origin response hides every header but the safelist.
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


@staff_router.patch(
    "/booking-inquiries/{inquiry_id}", response_model=schemas.BookingInquiryOut
)
async def staff_set_inquiry_status(
    inquiry_id: int,
    payload: schemas.InquiryStatusIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    principal.assert_may_access(payload.hotel_id)
    try:
        inquiry = await staff_svc.set_inquiry_status(
            db,
            inquiry_id=inquiry_id,
            hotel_id=payload.hotel_id,
            status=payload.status,
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    await db.commit()
    return inquiry


@staff_router.get("/knowledge/health", response_model=schemas.KnowledgeHealthOut)
async def knowledge_health(
    hotel_id: int = Depends(scoped_hotel_id), db: AsyncSession = Depends(get_db)
):
    """Flag knowledge the assistant cannot reliably answer from.

    Checks the policies staff typed in setup as well as ingested documents,
    because the measured hallucination came from a policy field containing
    "10/12" - the entry point, not the knowledge base.
    """
    from app.platform.models import HotelPolicy

    issues: list[schemas.KnowledgeIssue] = []

    policies = (
        await db.execute(
            select(HotelPolicy).where(HotelPolicy.hotel_id == hotel_id)
        )
    ).scalars().all()
    for policy in policies:
        label = policy.category.value.replace("_", " ").title() + " policy"
        for w in quality.assess(policy.content_text, label=f"The {label}"):
            issues.append(
                schemas.KnowledgeIssue(
                    source="policy", source_id=policy.id, title=label,
                    severity=w.severity, code=w.code, message=w.message,
                    excerpt=(policy.content_text or "")[:120],
                )
            )

    documents = (
        await db.execute(
            select(KnowledgeDocument).where(KnowledgeDocument.hotel_id == hotel_id)
        )
    ).scalars().all()
    for document in documents:
        for w in quality.assess(document.raw_content, label=f"{document.title!r}"):
            issues.append(
                schemas.KnowledgeIssue(
                    source="document", source_id=document.id,
                    title=document.title, severity=w.severity, code=w.code,
                    message=w.message,
                    excerpt=(document.raw_content or "")[:120],
                )
            )

    issues.sort(key=lambda i: 0 if i.severity == "high" else 1)
    return schemas.KnowledgeHealthOut(
        hotel_id=hotel_id,
        documents_checked=len(documents),
        policies_checked=len(policies),
        issues=issues,
    )


@staff_router.get("/usage", response_model=schemas.UsageOut)
async def staff_usage(
    hotel_id: int = Depends(scoped_hotel_id),
    db: AsyncSession = Depends(get_db),
):
    """This hotel against its ceilings: guest messages in the last 24 hours
    and model spend this month, and whether guests are being answered
    without a model because the spend ceiling is reached."""
    return await usage.report(db, hotel_id)


@staff_router.get("/degradation", response_model=schemas.DegradationOut)
async def staff_degradation(
    hotel_id: int = Depends(scoped_hotel_id),
    minutes: int = Query(default=15, ge=1, le=1440),
    db: AsyncSession = Depends(get_db),
):
    """Recent turns that fell back to rules because a model call failed.

    Deliberately keyless operation is not degradation and is not counted.
    """
    result = await staff_svc.degradation(db, hotel_id=hotel_id, minutes=minutes)
    return schemas.DegradationOut(**result.__dict__)
