"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { use } from "react";

import { AssistPanel } from "@/components/receptionist/AssistPanel";
import { OpenedBy } from "@/components/receptionist/OpenedBy";
import { StatusPill } from "@/components/receptionist/StatusPill";
import { SessionExpired } from "@/components/receptionist/SessionExpired";
import { StaffBar } from "@/components/receptionist/StaffBar";
import { Button } from "@/components/ui/Button";
import { useStaffSession } from "@/lib/session";
import { Section } from "@/components/ui/Section";
import { shortDateTime } from "@/lib/format";
import {
  RESOLUTIONS,
  StaffApiError,
  getConversation,
  handBack,
  sendStaffMessage,
  takeOver,
  setConversationStatus,
  type Conversation,
  type ConversationStatus,
  type Resolution,
} from "@/lib/staff";

// Short, because a guest is waiting on the other side while staff type.
const POLL_MS = 3000;

const SENDER_LABEL: Record<string, string> = {
  guest: "Guest",
  ai: "AI assistant",
  staff: "Staff",
};

export default function ConversationDetail({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const conversationId = Number(id);
  // The signed-in user's property; see the note in the dashboard page.
  const session = useStaffSession();
  const hotelId = session.hotelId;
  const myId = session.user?.id ?? null;

  const [conversation, setConversation] = useState<Conversation | null>(null);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);

  const logRef = useRef<HTMLDivElement>(null);

  const refresh = useCallback(async () => {
    try {
      setConversation(await getConversation(hotelId, conversationId));
      setAuthError(null);
      setError(null);
    } catch (err) {
      if (err instanceof StaffApiError && err.isAuthProblem) {
        setAuthError(err.message);
      } else {
        setError(
          err instanceof Error ? err.message : "Could not load the conversation."
        );
      }
    } finally {
      setLoaded(true);
    }
  }, [conversationId, hotelId]);

  useEffect(() => {
    refresh();
    let timer: ReturnType<typeof setInterval> | null = null;
    const start = () => {
      if (timer === null) timer = setInterval(refresh, POLL_MS);
    };
    const stop = () => {
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
    };
    const onVisibility = () => (document.hidden ? stop() : (refresh(), start()));
    if (!document.hidden) start();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      stop();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [refresh]);

  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [conversation?.messages.length]);

  async function changeStatus(status: ConversationStatus, resolution?: Resolution) {
    try {
      setConversation(
        await setConversationStatus(hotelId, conversationId, status, resolution)
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update status.");
    }
  }

  async function toggleTakeover() {
    if (!conversation) return;
    try {
      setConversation(
        conversation.handled_by_user_id === null
          ? await takeOver(hotelId, conversationId)
          : await handBack(hotelId, conversationId)
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not change who is handling this.");
    }
  }

  async function handleSend(ev: React.FormEvent) {
    ev.preventDefault();
    const content = draft.trim();
    if (!content || sending) return;
    setSending(true);
    try {
      setConversation(await sendStaffMessage(hotelId, conversationId, content));
      setDraft("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not send.");
    } finally {
      setSending(false);
    }
  }

  // What the assist panel searches for: the guest's latest message.
  const lastGuestMessage =
    [...(conversation?.messages ?? [])].reverse().find((m) => m.sender === "guest")
      ?.content ?? "";

  if (authError) return <SessionExpired message={authError} />;
  if (!loaded) return <p>Loading conversation…</p>;
  if (!conversation) {
    return (
      <>
        <div className="banner banner-error">
          {error || "Conversation not found."}
        </div>
        <a href="/staff">Back to dashboard</a>
      </>
    );
  }

  return (
    <>
      <StaffBar />

      <div className="dash-head">
        <div>
          <h1 className="page-title">
            Conversation #{conversation.id}{" "}
            <StatusPill status={conversation.status} />
          </h1>
          <p className="page-sub">
            {conversation.channel} · started {shortDateTime(conversation.started_at)}
            {conversation.resolved_at
              ? " · resolved " + shortDateTime(conversation.resolved_at)
              : ""}
          </p>
        </div>
        <a href="/staff">← All conversations</a>
      </div>

      {error && (
        <div className="banner banner-error" role="alert">
          {error}
        </div>
      )}

      {/* Who is talking to the guest. Before this, a staff reply left the
          AI answering the guest over the staff member. */}
      <div
        className={"banner " + (conversation.handled_by_user_id !== null ? "banner-ok" : "banner-info")}
        role="status"
      >
        <span>
          {conversation.handled_by_user_id === null
            ? "The AI is answering this guest. Taking over, or sending a reply, silences it."
            : conversation.handled_by_user_id === myId
              ? "You are handling this conversation. The AI is silent until you hand it back."
              : `${conversation.handled_by ?? "A staff member"} is handling this conversation. The AI is silent.`}
        </span>{" "}
        <Button type="button" onClick={toggleTakeover}>
          {conversation.handled_by_user_id === null ? "Take over" : "Hand back to AI"}
        </Button>
      </div>

      <Section
        title={conversation.status === "resolved" ? "Closed" : "Close this conversation"}
        hint={
          conversation.status === "resolved"
            ? "It moves back to the queue if you reopen it, or if the guest asks for a person."
            : "Say how it ended. It moves to Done."
        }
      >
        {conversation.status === "resolved" ? (
          <div className="filters">
            <span className="row-meta">
              {RESOLUTIONS.find((r) => r.key === conversation.resolution)?.label ?? "Resolved"}
              {conversation.resolved_at ? " · " + shortDateTime(conversation.resolved_at) : ""}
            </span>
            <Button type="button" onClick={() => changeStatus("active")}>
              Reopen
            </Button>
          </div>
        ) : (
          <div className="filters">
            {RESOLUTIONS.map((r) => (
              <Button
                key={r.key}
                type="button"
                title={r.hint}
                onClick={() => changeStatus("resolved", r.key)}
              >
                {r.label}
              </Button>
            ))}
          </div>
        )}
      </Section>

      <div className="convo-layout">
        <div>
      <Section
        title="Transcript"
        hint="Everything the guest and the AI have said, in order."
      >
        <div className="transcript" ref={logRef}>
          {conversation.messages.map((m) => (
            <div key={m.id} className={"msg msg-" + m.sender}>
              <div className="msg-who">
                {SENDER_LABEL[m.sender] || m.sender} ·{" "}
                {shortDateTime(m.created_at)}
              </div>
              {m.content}
            </div>
          ))}
        </div>

        <form className="composer" onSubmit={handleSend}>
          {/* Multi-line: a passage inserted from the knowledge panel is
              edited here before sending. Enter sends; Shift+Enter breaks
              the line. */}
          <textarea
            rows={3}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                e.currentTarget.form?.requestSubmit();
              }
            }}
            placeholder={
              conversation.handled_by_user_id === null
                ? "Reply to the guest. Sending takes over from the AI."
                : "Reply to the guest. They see it in the chat within seconds."
            }
            aria-label="Reply to the guest"
            disabled={sending}
          />
          <Button
            type="submit"
            variant="primary"
            disabled={sending || !draft.trim()}
          >
            {sending ? "Sending…" : "Send"}
          </Button>
        </form>
      </Section>
        </div>
        <AssistPanel
          hotelId={hotelId}
          question={lastGuestMessage}
          onInsert={(text) => setDraft((d) => (d.trim() ? d.trimEnd() + " " : "") + text)}
        />
      </div>

      <OpenedBy hotelId={hotelId} conversationId={conversationId} />
    </>
  );
}
