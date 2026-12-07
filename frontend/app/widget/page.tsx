"use client";

import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/Button";
import {
  ChatApiError,
  HANDOFF_LABELS,
  LANGUAGE_LABELS,
  getHotelName,
  getTranscript,
  requestHuman,
  sendMessage,
  type Citation,
  type DetectedLanguage,
} from "@/lib/chat";

/**
 * Guest chat widget.
 *
 * Mobile-first and iframe-friendly, per UI_UX_PLAN. Language is detected
 * automatically from what the guest types - English, Romanized Nepali or
 * Devanagari - with no picker, per UI_UX_PLAN.
 *
 * Two ways in:
 *   /widget?hotel=12           a page of its own (a link, a QR code)
 *   /widget?hotel=12&embed=1   inside the iframe public/embed.js mounts on
 *                              the hotel's own website
 *
 * The conversation survives the guest moving between pages of the hotel's
 * site: each page load mounts a fresh iframe, so the id and token are kept
 * in sessionStorage and the transcript is reloaded from the server. Scoped
 * to the tab, so a shared computer does not hand one guest's chat to the
 * next person who opens the site tomorrow.
 */

interface Bubble {
  id: number;
  role: "guest" | "ai" | "staff" | "note" | "error";
  text: string;
  citations?: Citation[];
  meta?: string;
}

// Used only when the URL names no hotel, i.e. the single-property setup
// this page was built for before the embed snippet existed.
const DEFAULT_HOTEL_ID = Number(process.env.NEXT_PUBLIC_WIDGET_HOTEL_ID || "1");

/** Which hotel, and whether we are inside the embed iframe. Read from the
 *  URL after mount: there is no `window` during the static render. */
function readLocation(): { hotelId: number; embedded: boolean } {
  const params = new URLSearchParams(window.location.search);
  const raw = Number(params.get("hotel"));
  return {
    hotelId: Number.isInteger(raw) && raw > 0 ? raw : DEFAULT_HOTEL_ID,
    embedded: params.get("embed") === "1",
  };
}

interface SavedChat {
  conversationId: number;
  token: string;
}

const storageKey = (hotelId: number) => "hospitalityos.chat." + hotelId;

// Storage can throw (blocked third-party storage, private modes). Losing the
// conversation on navigation is an acceptable fallback; crashing is not.
function loadChat(hotelId: number): SavedChat | null {
  try {
    const raw = window.sessionStorage.getItem(storageKey(hotelId));
    if (!raw) return null;
    const saved = JSON.parse(raw) as Partial<SavedChat>;
    return typeof saved.conversationId === "number" && typeof saved.token === "string"
      ? { conversationId: saved.conversationId, token: saved.token }
      : null;
  } catch {
    return null;
  }
}

function saveChat(hotelId: number, chat: SavedChat | null) {
  try {
    if (chat) window.sessionStorage.setItem(storageKey(hotelId), JSON.stringify(chat));
    else window.sessionStorage.removeItem(storageKey(hotelId));
  } catch {
    /* see loadChat */
  }
}

/** Tell the page embedding us to close the panel. Only meaningful in embed mode. */
function askParentToClose() {
  window.parent.postMessage({ type: "hospitalityos:close" }, "*");
}

const GREETING =
  "Hello! I can answer questions about the hotel — rooms and rates, " +
  "check-in times, dining, and things to do nearby. What would you like " +
  "to know?";

/** The opening bubble, naming the hotel once its name has loaded. The
 *  Nepali line tells a Nepali guest, before they type anything, that
 *  writing in Nepali works. */
function greeting(hotelName: string | null | undefined): string {
  const base = hotelName
    ? GREETING.replace("about the hotel", "about " + hotelName)
    : GREETING;
  return base + " नेपालीमा पनि सोध्न सक्नुहुन्छ।";
}

export default function WidgetPage() {
  const [bubbles, setBubbles] = useState<Bubble[]>([
    { id: 0, role: "ai", text: GREETING },
  ]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [hotelId, setHotelId] = useState<number | null>(null);
  // The hotel's own name in the header - the only identity a guest sees.
  // undefined while it loads (the header stays blank rather than flashing
  // a generic label), null if it could not be loaded.
  const [hotelName, setHotelName] = useState<string | null | undefined>(undefined);
  const [embedded, setEmbedded] = useState(false);
  const [conversationId, setConversationId] = useState<number | null>(null);
  // The guest's key to this conversation, issued on its first turn. A ref,
  // not state: it never changes what is rendered, and the polling effect
  // must read the current value without re-subscribing.
  const tokenRef = useRef<string | null>(null);
  const [escalated, setEscalated] = useState(false);
  // Auto-detected, never chosen by the guest (UI_UX_PLAN: no language picker).
  const [language, setLanguage] = useState<DetectedLanguage | null>(null);

  const nextId = useRef(1);
  const logRef = useRef<HTMLDivElement>(null);
  // Ids already rendered, so polling only appends what is genuinely new.
  const seenServerIds = useRef<Set<number>>(new Set());
  // Who the guest was last told is handling the chat (null: the AI).
  const handledByRef = useRef<string | null>(null);

  // Resolve the hotel, then pick up a conversation this tab already started
  // (the guest navigated to another page of the hotel's site).
  useEffect(() => {
    const where = readLocation();
    setHotelId(where.hotelId);
    setEmbedded(where.embedded);
    getHotelName(where.hotelId).then((name) => {
      setHotelName(name);
      if (name) document.title = "Chat with " + name;
    });

    const saved = loadChat(where.hotelId);
    if (!saved) return;
    let cancelled = false;
    getTranscript(where.hotelId, saved.conversationId, saved.token)
      .then((t) => {
        if (cancelled) return;
        tokenRef.current = saved.token;
        const restored: Bubble[] = [{ id: 0, role: "ai", text: GREETING }];
        for (const m of t.messages) {
          if (m.sender === "staff") seenServerIds.current.add(m.id);
          restored.push({ id: nextId.current++, role: m.sender, text: m.content });
        }
        setBubbles(restored);
        handledByRef.current = t.handled_by ?? null;
        setEscalated(t.status === "escalated");
        setConversationId(t.id);
      })
      .catch(() => {
        // Gone, or the token no longer opens it: start fresh, quietly.
        saveChat(where.hotelId, null);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Escape closes the panel, as it would any dialog. Inside the iframe the
  // host page never sees the key press, so we have to pass it on.
  useEffect(() => {
    if (!embedded) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") askParentToClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [embedded]);

  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [bubbles, busy]);

  // Poll for staff replies. Without this, "a staff member will join" is a
  // promise the guest never sees fulfilled: a human answering in the
  // dashboard would land in the database and nowhere else.
  useEffect(() => {
    if (conversationId === null || hotelId === null) return;
    const hotel = hotelId;
    let cancelled = false;

    async function poll() {
      try {
        const t = await getTranscript(
          hotel,
          conversationId as number,
          tokenRef.current
        );
        if (cancelled) return;
        // Say who joined, and when the AI is back - once per change, not
        // per poll (handledByRef is what the guest was last told). Joining
        // is announced before the person's first message; the AI's return
        // after their last one, or the order reads backwards.
        const handler = t.handled_by ?? null;
        const changed = handler !== handledByRef.current;
        const wasHandled = handledByRef.current !== null;
        if (changed && handler) {
          push({
            role: "note",
            text: (handler === "Reception" ? "Someone" : handler) + " from reception has joined the chat.",
          });
        }
        const fresh = t.messages.filter(
          (m) => m.sender === "staff" && !seenServerIds.current.has(m.id)
        );
        for (const m of fresh) {
          seenServerIds.current.add(m.id);
          push({ role: "staff", text: m.content });
        }
        if (changed && !handler && wasHandled) {
          push({ role: "note", text: "You are chatting with the AI assistant again." });
        }
        handledByRef.current = handler;
        // Handed back: the button offers a person again.
        setEscalated(t.status === "escalated");
      } catch {
        // Transient failures are not worth interrupting the guest over.
      }
    }

    let timer: ReturnType<typeof setInterval> | null = null;
    const start = () => {
      if (timer === null) timer = setInterval(poll, 3000);
    };
    const stop = () => {
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
    };
    const onVisibility = () => (document.hidden ? stop() : (poll(), start()));

    poll();
    if (!document.hidden) start();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      cancelled = true;
      stop();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [conversationId, hotelId]);

  function push(bubble: Omit<Bubble, "id">) {
    setBubbles((prev) => [...prev, { ...bubble, id: nextId.current++ }]);
  }

  async function handleSend(ev: React.FormEvent) {
    ev.preventDefault();
    const text = draft.trim();
    if (!text || busy || hotelId === null) return;
    setDraft("");
    await send(text);
  }

  async function send(text: string) {
    if (hotelId === null) return;
    push({ role: "guest", text });
    setBusy(true);

    try {
      const reply = await sendMessage(
        hotelId,
        text,
        conversationId,
        tokenRef.current
      );
      // Set before the id, so the polling effect the id triggers has it.
      if (reply.conversation_token) {
        tokenRef.current = reply.conversation_token;
        saveChat(hotelId, {
          conversationId: reply.conversation_id,
          token: reply.conversation_token,
        });
      }
      setConversationId(reply.conversation_id);
      setLanguage(reply.language);
      // Escalation can now be triggered by what the guest types, not
      // just the button, so the button must reflect the real status.
      if (reply.conversation_status === "escalated") setEscalated(true);
      // A staff member has taken over: the AI sent nothing, so there is
      // nothing to show. Their reply arrives through the poll below.
      if (reply.intent === "staff" || !reply.reply) return;
      push({
        role: reply.intent === "escalation" ? "note" : "ai",
        text: reply.reply,
        // Only cite when the answer was actually grounded. A greeting or a
        // refusal has nothing to cite, and showing sources would imply the
        // reply came from the knowledge base when it did not.
        citations: reply.intent === "answer" ? reply.citations : [],

        meta:
          reply.model +
          (reply.latency_ms ? " | " + reply.latency_ms + "ms" : "") +
          (reply.search_text ? " | searched: " + reply.search_text : ""),
      });
    } catch (err) {
      push({
        role: "error",
        text:
          err instanceof ChatApiError
            ? err.message
            : "Something went wrong. Please try again.",
      });
    } finally {
      setBusy(false);
    }
  }

  async function handleRequestHuman() {
    if (escalated || busy || hotelId === null) return;
    if (!conversationId) {
      // Nothing to escalate yet: the button needs a conversation, and a
      // guest who opens the chat wanting a person should not have to ask a
      // question first. Saying so in chat creates the conversation and is
      // recognised by rules in every language, model or no model.
      await send(HANDOFF_LABELS[language ?? "en"].ask);
      return;
    }
    try {
      await requestHuman(hotelId, conversationId, tokenRef.current);
      setEscalated(true);
      push({
        role: "note",
        text: HANDOFF_LABELS[language ?? "en"].note,
      });
    } catch (err) {
      push({
        role: "error",
        text:
          err instanceof ChatApiError ? err.message : "Could not reach staff.",
      });
    }
  }

  return (
    <div className={"widget" + (embedded ? " widget-embedded" : "")}>
      <header className="widget-header">
        <h1 className="widget-title">
          {hotelName === undefined ? "\u00a0" : (hotelName ?? "Chat with us")}
          <span className="widget-badge">AI assistant</span>
        </h1>
        {embedded && (
          <button
            type="button"
            className="widget-close"
            aria-label="Close chat"
            onClick={askParentToClose}
          >
            ×
          </button>
        )}
        <p className="widget-sub">
          Answers come from this hotel&apos;s own information. English and
          Nepali both work. Ask for a person any time.
        </p>
        {/* Before the guest types anything (doc 14, F). "AI assistant" in
            the badge says what is answering; it did not say that people
            read the chat or that it is kept. */}
        <p className="widget-privacy">
          You are chatting with an AI. The hotel&apos;s staff can read this
          conversation, and it is saved.
        </p>
      </header>

      <div className="widget-log" ref={logRef} aria-live="polite">
        {bubbles.map((b) => (
          <div key={b.id} style={{ display: "contents" }}>
            <div
              className={
                b.role === "guest"
                  ? "bubble bubble-guest"
                  : b.role === "note"
                    ? "bubble bubble-note"
                    : b.role === "error"
                      ? "bubble bubble-error"
                      : b.role === "staff"
                        ? "bubble bubble-staff"
                        : "bubble bubble-ai"
              }
            >
              {b.id === 0 ? greeting(hotelName) : b.text}
            </div>
            {b.citations && b.citations.length > 0 && (
              <div className="cites">
                {/* One chip per document, not per passage: three passages
                    from one room's page used to show its title three times. */}
                {b.citations
                  .filter(
                    (c, i, all) =>
                      all.findIndex((o) => o.document_id === c.document_id) === i
                  )
                  .map((c) => (
                    <span
                      className="cite"
                      key={c.document_id}
                      title={"similarity " + c.score.toFixed(3)}
                    >
                      {c.document_title}
                    </span>
                  ))}
              </div>
            )}
          </div>
        ))}

        {busy && (
          <div className="bubble bubble-ai">
            <span className="typing" aria-label="Assistant is typing">
              <i />
              <i />
              <i />
            </span>
          </div>
        )}
      </div>

      <form className="composer" onSubmit={handleSend}>
        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="Ask in English or नेपाली"
          aria-label="Your message"
          disabled={busy || hotelId === null}
        />
        <Button type="submit" variant="primary" disabled={busy || !draft.trim()}>
          Send
        </Button>
      </form>

      <div className="widget-foot">
        <Button
          type="button"
          variant="link"
          onClick={handleRequestHuman}
          disabled={escalated || busy || hotelId === null}
        >
          {escalated
            ? HANDOFF_LABELS[language ?? "en"].done
            : HANDOFF_LABELS[language ?? "en"].button}
        </Button>
        {/* Nothing before the first message: "not started" and an empty
            id were internal state, not something a guest needs. Once a
            conversation exists its number is shown, so a guest who phones
            the desk can quote it. */}
        {conversationId !== null && (
          <span className="widget-meta">
            {language ? LANGUAGE_LABELS[language] + " · " : ""}
            {"#" + conversationId}
          </span>
        )}
      </div>
    </div>
  );
}
