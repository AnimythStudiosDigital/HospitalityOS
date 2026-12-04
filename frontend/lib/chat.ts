// Chat API client for the guest widget.
//
// No staff auth: the widget is public by design. hotel_id identifies the
// property.
//
// A conversation, once started, is reachable only with the token the
// backend issued on its first turn (`conversation_token`). Conversation
// ids are sequential, so the id alone proves nothing; the token is what
// lets this tab - and only this tab - read and continue its own thread.
// It travels in a header, not the URL, so it stays out of access logs.

import { API_BASE } from "./apiBase";

const BASE = API_BASE;

const TOKEN_HEADER = "X-Conversation-Token";

export interface Citation {
  chunk_id: number;
  document_id: number;
  document_title: string;
  score: number;
}

export type ChatIntent =
  | "smalltalk"
  | "answer"
  | "refusal"
  | "booking"
  | "escalation"
  | "stood_down"
  /** A staff member has taken over: the AI sent nothing. */
  | "staff";

export type ConversationStatus = "active" | "escalated" | "resolved";

export type DetectedLanguage = "en" | "ne_romanized" | "ne_devanagari";

export const LANGUAGE_LABELS: Record<DetectedLanguage, string> = {
  en: "English",
  ne_romanized: "Nepali (Romanized)",
  ne_devanagari: "नेपाली",
};

/**
 * The "talk to a person" button, in the guest's language. It is the one
 * route to staff that needs no model and no typed phrase, so a Nepali guest
 * must be able to read it. English until the first reply says otherwise.
 */
export const HANDOFF_LABELS: Record<
  DetectedLanguage,
  { button: string; done: string; note: string; ask: string }
> = {
  en: {
    ask: "I would like to talk to a person.",
    button: "Talk to a person",
    done: "Staff notified",
    note: "A staff member has been asked to join this conversation.",
  },
  ne_romanized: {
    ask: "Ma staff sanga kura garna chahanchhu.",
    button: "Staff sanga kura garnus",
    done: "Staff lai khabar gariyo",
    note: "Staff lai yo kurakani ma aauna bhaniyeko cha.",
  },
  ne_devanagari: {
    ask: "म स्टाफसँग कुरा गर्न चाहन्छु।",
    button: "स्टाफसँग कुरा गर्नुहोस्",
    done: "स्टाफलाई खबर गरियो",
    note: "स्टाफलाई यो कुराकानीमा आउन भनिएको छ।",
  },
};

export interface ChatReply {
  conversation_id: number;
  reply: string;
  intent: ChatIntent;
  conversation_status: ConversationStatus;
  language: DetectedLanguage;
  /** The English text actually searched, when the question was translated. */
  search_text: string | null;
  grounded: boolean;
  citations: Citation[];
  provider: string;
  model: string;
  latency_ms: number;
  top_score: number | null;
  /** Only on the turn that started the conversation. Keep it; it is never sent again. */
  conversation_token: string | null;
}

export type Sender = "guest" | "ai" | "staff";

export interface TranscriptMessage {
  id: number;
  sender: Sender;
  content: string;
  language_detected: string | null;
  created_at: string;
}

export interface Transcript {
  id: number;
  hotel_id: number;
  channel: string;
  status: "active" | "escalated" | "resolved";
  started_at: string;
  resolved_at: string | null;
  messages: TranscriptMessage[];
  /** First name of the staff member handling this, if one has taken over. */
  handled_by?: string | null;
}

export class ChatApiError extends Error {}

function tokenHeader(token: string | null): Record<string, string> {
  return token ? { [TOKEN_HEADER]: token } : {};
}

async function post<T>(
  path: string,
  body: unknown,
  token: string | null = null
): Promise<T> {
  let res: Response;
  try {
    res = await fetch(BASE + path, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...tokenHeader(token) },
      body: JSON.stringify(body),
    });
  } catch {
    throw new ChatApiError(
      "Cannot reach the assistant. Is the backend running?"
    );
  }
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = (data as { detail?: unknown } | null)?.detail;
    throw new ChatApiError(
      typeof detail === "string" ? detail : "Request failed (" + res.status + ")."
    );
  }
  return data as T;
}

export const sendMessage = (
  hotelId: number,
  message: string,
  conversationId: number | null,
  token: string | null
) =>
  post<ChatReply>(
    "/api/receptionist/chat",
    { hotel_id: hotelId, message, conversation_id: conversationId },
    conversationId === null ? null : token
  );

export const requestHuman = (
  hotelId: number,
  conversationId: number,
  token: string | null
) =>
  post<Transcript>(
    "/api/receptionist/conversations/" + conversationId + "/request-human",
    { hotel_id: hotelId },
    token
  );

export async function getTranscript(
  hotelId: number,
  conversationId: number,
  token: string | null
): Promise<Transcript> {
  const res = await fetch(
    BASE +
      "/api/receptionist/conversations/" +
      conversationId +
      "?hotel_id=" +
      hotelId,
    { headers: tokenHeader(token) }
  );
  if (!res.ok) throw new ChatApiError("Could not load the conversation.");
  return (await res.json()) as Transcript;
}

/** The hotel's public name, for the widget header. Null if unavailable. */
export async function getHotelName(hotelId: number): Promise<string | null> {
  try {
    const res = await fetch(BASE + "/api/receptionist/hotels/" + hotelId + "/public");
    if (!res.ok) return null;
    const body = (await res.json()) as { name?: unknown };
    return typeof body.name === "string" && body.name.trim() ? body.name : null;
  } catch {
    return null;
  }
}
