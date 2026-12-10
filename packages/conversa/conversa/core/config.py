"""
App-wide settings, read from environment variables (see .env.example).
Model selection stays out of here on purpose — that lives in model_router.py,
the single source of truth for AI model strings.
"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://hospitalityos:devpassword@postgres:5432/hospitalityos"
    redis_url: str = "redis://redis:6379/0"
    cors_origins: list[str] = ["http://localhost:3000"]

    # --- public chat rate limits (see backend/app/core/ratelimit.py) ---
    # The guest chat is open to the internet and every message can cost a
    # model call, so it is metered per visitor, per conversation and per
    # hotel. Sized so a real guest never meets them: a person typing reads
    # each reply first, which is well under one message every few seconds.
    #
    # Per IP is deliberately generous, because a hotel lobby's guests share
    # one public IP. The per-hotel ceiling is the backstop against a spread
    # attack that no single IP limit sees; it caps one property's spend.
    rate_limit_enabled: bool = True
    chat_per_ip_per_minute: int = 20
    chat_per_ip_per_hour: int = 200
    chat_per_conversation_per_minute: int = 10
    chat_per_hotel_per_hour: int = 1000
    # Per-tenant ceilings (security batch, 10 Dec). Defaults for every
    # hotel; a platform admin can set either per hotel
    # (PUT /platform/hotels/{id}/limits).
    #   Guest messages in any 24 hours, both channels together. Over it a
    #   message is treated like one over the hourly ceiling above.
    chat_per_hotel_per_day: int = 3000
    #   Model spend this calendar month (UTC), in the currency of
    #   AI_CHAT_COST_PER_1M_INPUT/OUTPUT, summed from ai_requests. Over it
    #   the hotel's guests are answered without a model (rules and the
    #   hotel's own passages) until the month turns. None = no ceiling;
    #   without those cost rates set there is nothing to sum anyway.
    ai_cost_per_hotel_per_month: float | None = None
    human_requests_per_ip_per_10min: int = 5
    # WhatsApp proves the sender (a phone number), so it is limited per
    # sender per hotel instead of per IP - every message arrives from Meta's
    # servers. Generous: a guest typing "hi", "I want to book", "2 people"
    # as three messages is normal. WhatsApp also counts toward the hotel's
    # hourly ceiling above, one budget across channels.
    # Stale conversations (`make conversations-expire`, daily), counted in
    # days since the conversation's last message:
    #   waiting on guest  staff spoke last; closed as no_reply after this
    #   needs you         a guest is waiting for a person; flagged overdue
    #                     after the first, closed as unanswered (a miss)
    #                     after the second - never closed quietly
    stale_waiting_on_guest_days: int = 7
    stale_needs_you_overdue_days: int = 3
    stale_needs_you_close_days: int = 14
    whatsapp_per_sender_per_minute: int = 10
    whatsapp_per_sender_per_hour: int = 60
    # Prefix for every rate-limit key. Tests set a fresh one per test so
    # counters cannot leak between them; production never changes it.
    rate_limit_namespace: str = "rl"

    # --- retrieval-augmented chat (Slice C) ---
    # How many chunks to retrieve per question.
    chat_top_k: int = 4
    # Minimum cosine similarity for a chunk to count as relevant. Below this
    # the assistant refuses without calling a model at all.
    #
    # MEASURED, and the result is important: this floor does NOT cleanly
    # separate answerable from unanswerable questions. On the Slice B corpus
    # the lowest in-scope score was 0.283 ("When can I get into my room?")
    # while the highest out-of-scope score was 0.434 ("What time does your
    # spa and bowling alley open?"). They overlap, because embeddings measure
    # topical similarity, not answerability - a plausible-sounding hotel
    # question retrieves plausible-looking hotel chunks.
    #
    # So the floor is a cheap first-pass filter for obvious noise (foreign
    # topics, nonsense), NOT the hallucination guarantee on its own. The
    # grounding instruction in the system prompt is the second and stronger
    # line of defence. 0.20 is set low deliberately: raising it starts
    # refusing real questions long before it stops the dangerous ones.
    chat_min_score: float = 0.20
    # --- follow-up contextualisation ---
    # Rewrite a fragment ("for a single bed") into a standalone question
    # before retrieval, using the last few turns. Heuristics gate the
    # model call, so a standalone question costs nothing extra. False
    # restores the previous behaviour exactly.
    chat_contextualise: bool = True
    # Turns of history shown to the rewriter. Four is two exchanges - the
    # reference being resolved is almost always in the last one.
    chat_contextualise_turns: int = 4
    # Hard ceiling on how long we WAIT for the rewrite. _fast_call sleeps
    # between retries, so an unbounded wait is a real risk; past this we
    # search the guest's own words instead.
    chat_contextualise_timeout_s: float = 2.0

    # --- hybrid retrieval ---
    # Combine pgvector similarity with Postgres full-text search, so a rare
    # literal token (a payment brand, a room name) is found even when the
    # sentence around it drowns the embedding. Measured before this
    # existed: "Do you take eSewa?" scored 0.177 and returned a passage
    # about lakes. Set false to fall back to pure vector search - the two
    # are score-compatible, so the floor below needs no adjustment.
    chat_hybrid_retrieval: bool = True
    # Ceiling on what lexical evidence alone contributes. At 0.5 a perfect
    # lexical match on an otherwise unrelated chunk (vector 0.05) reaches
    # 0.53 - above the floor, deliberately: a term appearing in exactly one
    # chunk of the corpus is worth putting in front of the model. Raising
    # this admits more marginal passages; lowering it re-opens the bug.
    chat_lexical_weight: float = 0.5

    # Prior turns replayed to the model for follow-up questions.
    chat_history_turns: int = 6

    # --- automatic escalation (US-4) ---
    # Hand a conversation to a human without waiting to be asked, when the
    # guest says the assistant is not helping, or when the assistant has
    # dead-ended several questions in a row.
    chat_auto_escalate: bool = True
    # Consecutive refusals before handing over, counting the one about to
    # be sent. 3, not 2: two unanswerable questions in a row is common and
    # unremarkable (a guest asking about a spa and a casino that do not
    # exist). Three is a pattern. Every false escalation interrupts a real
    # person, and staff who are pulled into three non-conversations stop
    # trusting the queue. Set to 0 to disable this trigger alone.
    chat_dead_end_turns: int = 3

    # --- staff accounts / JWT ---
    # Signing secret for staff session tokens. EMPTY MEANS LOGIN IS
    # DISABLED (503), never a built-in default: a shipped default secret
    # is forgeable by anyone who can read this repo.
    jwt_secret: str = ""
    # One working shift. Long enough that staff are not re-typing a
    # password between guests, short enough that a laptop left open in the
    # lobby stops being a session by morning.
    jwt_expire_minutes: int = 12 * 60

    # Secure flag on the session cookie. MUST be true anywhere the site is
    # served over HTTPS; false locally because a Secure cookie is simply
    # never stored on http://localhost, which looks like "login silently
    # does nothing".
    cookie_secure: bool = False
    # The interactive API docs (/docs, /redoc) and the schema behind them
    # (/openapi.json). Off unless switched on: they list every route,
    # parameter and model, which is a map for anyone probing the API and
    # no use to a guest or a hotel. The dev compose file switches them on.
    api_docs: bool = False
    # Domain for the session cookie. Empty = host-only, which is right
    # unless the API and the UI sit on different subdomains.
    cookie_domain: str = ""

    # --- multilingual (Slice D) ---
    # Translate Nepali questions to English before retrieval. Slice B
    # measured why this matters: a native-Devanagari question scored 0.17
    # against the English corpus and its answer was not in the top three.
    chat_translate_queries: bool = True
    # When the deterministic detector cannot decide, spend a FAST_MODEL call
    # to classify. Turn off to stay entirely free and default to English.
    chat_language_model_fallback: bool = True

    # --- WhatsApp Cloud API (channels/whatsapp.py) ---
    # All four empty means WhatsApp is OFF: the webhook answers 503 and
    # nothing is sent. Platform-level, not per hotel - one Meta app serves
    # every hotel; each hotel is routed by its own phone_number_id.
    #
    # The string Meta echoes back when the webhook is first registered.
    # Any value you choose; set the same one in the Meta app dashboard.
    whatsapp_verify_token: str = ""
    # The Meta app's secret. Every webhook is signed with it (HMAC-SHA256,
    # X-Hub-Signature-256) and an unsigned or mis-signed one is refused, so
    # nobody can post fake guest messages into a hotel's queue.
    whatsapp_app_secret: str = ""
    # A system-user access token with whatsapp_business_messaging.
    whatsapp_access_token: str = ""
    whatsapp_graph_url: str = "https://graph.facebook.com/v21.0"
    # Per send: a network error or a 5xx is retried this many times, with
    # a short backoff, before the message is recorded as failed (and left
    # for `make channels-retry`).
    whatsapp_send_retries: int = 2
    whatsapp_send_timeout_s: float = 10.0
    # A failed send is retried by channels-retry until this many attempts.
    whatsapp_max_delivery_attempts: int = 5
    # The approved template that asks a guest to write back when a reply is
    # ready but WhatsApp's 24-hour window has closed. Empty = off: such a
    # reply is recorded as failed, with the reason, and never sent. It must
    # exist, approved, in every hotel's WhatsApp Business Account, with ONE
    # body variable ({{1}} = the hotel's name) and ONE quick-reply button.
    # See docs/01-platform/DEPLOYMENT.md for the exact wording to submit.
    whatsapp_reopen_template: str = ""
    # The template's language code per guest language (dialog/language.py),
    # as Meta names them. A guest language not listed gets "en"'s. Only
    # add a language the template has an approved translation in: Meta
    # refuses a send in any other.
    whatsapp_reopen_template_languages: dict[str, str] = {"en": "en"}
    # Photos, voice notes and documents guests send are downloaded (Meta's
    # links to them expire within minutes) and kept for staff, in Postgres.
    # Off = staff see "[image]" and the caption, as before, and nothing is
    # kept. Larger than the cap: not downloaded, and staff are told so.
    # 16 MB covers WhatsApp's own limits for photos, voice notes and video;
    # only documents can be bigger.
    whatsapp_media_download: bool = True
    whatsapp_media_max_bytes: int = 16 * 1024 * 1024


settings = Settings()
