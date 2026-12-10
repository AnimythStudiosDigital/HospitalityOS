// Staff dashboard API client.
//
// Every call carries the httpOnly staff session cookie (credentials:
// "include"); nothing here can read it. The old shared X-Staff-Token and
// its localStorage copy are gone - see backend/app/core/auth.py.

import { API_BASE } from "./apiBase";

const BASE = API_BASE;

export type ConversationStatus = "active" | "escalated" | "resolved";
export type InquiryStatus = "new" | "contacted" | "confirmed" | "lost";

export const CONVERSATION_STATUSES: ConversationStatus[] = [
  "active",
  "escalated",
  "resolved",
];
export const INQUIRY_STATUSES: InquiryStatus[] = [
  "new",
  "contacted",
  "confirmed",
  "lost",
];

export interface Metrics {
  conversations_total: number;
  escalated: number;
  resolved: number;
  inquiries_new: number;
  /** Queue tab counts. */
  needs_you: number;
  waiting_on_guest: number;
  done: number;
}

export type Queue = "needs_you" | "waiting_on_guest" | "done";
export const QUEUES: { key: Queue; label: string }[] = [
  { key: "needs_you", label: "Needs you" },
  { key: "waiting_on_guest", label: "Waiting on guest" },
  { key: "done", label: "Done" },
];

export type Resolution = "answered" | "booked" | "lost" | "spam";
export const RESOLUTIONS: { key: Resolution; label: string; hint: string }[] = [
  { key: "answered", label: "Answered", hint: "The guest got what they needed." },
  { key: "booked", label: "Booked", hint: "It became a booking." },
  { key: "lost", label: "Lost", hint: "They went elsewhere or stopped replying." },
  { key: "spam", label: "Spam", hint: "Not a real guest." },
];

// Written only by the daily stale-conversation job, never chosen by staff,
// so not among the RESOLUTIONS buttons above. Labels only.
const CLOSED_BY_SILENCE: Record<string, string> = {
  no_reply: "No reply from guest",
  unanswered: "Unanswered",
};

/** The label for any resolution a conversation can carry. */
export const resolutionLabel = (key: string | null | undefined): string | undefined =>
  key ? (RESOLUTIONS.find((r) => r.key === key)?.label ?? CLOSED_BY_SILENCE[key]) : undefined;

export interface ConversationSummary {
  id: number;
  status: ConversationStatus;
  channel: string;
  started_at: string;
  resolved_at: string | null;
  message_count: number;
  last_message_at: string | null;
  last_message_preview: string | null;
  awaiting_staff: boolean;
  /** Why it was escalated (US-4). null means the guest asked outright. */
  escalation_trigger: string | null;
  escalation_reason: string | null;
  queue: Queue;
  resolution: Resolution | null;
  handled_by_user_id: number | null;
}

export interface TranscriptMessage {
  id: number;
  sender: "guest" | "ai" | "staff";
  content: string;
  language_detected: string | null;
  created_at: string;
}

export interface Conversation {
  id: number;
  hotel_id: number;
  channel: string;
  status: ConversationStatus;
  started_at: string;
  resolved_at: string | null;
  messages: TranscriptMessage[];
  /** Set while a staff member has taken over; the AI is silent. */
  handled_by: string | null;
  handled_by_user_id: number | null;
  taken_over_at: string | null;
  resolution: Resolution | null;
}

export interface BookingInquiry {
  id: number;
  conversation_id: number;
  hotel_id: number;
  check_in_date: string;
  check_out_date: string;
  guest_count: number;
  room_type_preference: string | null;
  status: InquiryStatus;
  raw_request: string | null;
  created_at: string;
}

export interface KnowledgeIssue {
  source: string;
  source_id: number;
  title: string;
  severity: "high" | "low";
  code: string;
  message: string;
  excerpt: string;
}

export interface KnowledgeHealth {
  hotel_id: number;
  documents_checked: number;
  policies_checked: number;
  issues: KnowledgeIssue[];
}

export interface Degradation {
  degraded: boolean;
  window_minutes: number;
  events: number;
  last_at: string | null;
  providers: string[];
  by_purpose: Record<string, number>;
}

export class StaffApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
  /** 401: no valid session. 503: the server has no JWT_SECRET configured. */
  get isAuthProblem() {
    return this.status === 401 || this.status === 503;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(BASE + path, {
      ...init,
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        ...(init?.headers || {}),
      },
    });
  } catch {
    throw new StaffApiError(
      "Cannot reach the API. Is the backend running?",
      0
    );
  }

  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = (body as { detail?: unknown } | null)?.detail;
    throw new StaffApiError(
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? validationMessage(detail)
          : "Request failed (" + res.status + ").",
      res.status
    );
  }
  return body as T;
}

/** FastAPI's 422 list, as one readable sentence ("Value error, " stripped). */
function validationMessage(detail: unknown[]): string {
  const msgs = detail
    .map((d) => (d as { msg?: unknown }).msg)
    .filter((m): m is string => typeof m === "string")
    .map((m) => m.replace(/^Value error, /, ""));
  return msgs.length ? msgs.join(" ") : "Please check the form and try again.";
}

const q = (hotelId: number, status?: string) =>
  "?hotel_id=" + hotelId + (status ? "&status=" + status : "");

export const getMetrics = (hotelId: number) =>
  request<Metrics>("/api/receptionist/staff/metrics?hotel_id=" + hotelId);

export const listConversations = (hotelId: number, queue?: Queue) =>
  request<ConversationSummary[]>(
    "/api/receptionist/staff/conversations?hotel_id=" + hotelId +
      (queue ? "&queue=" + queue : "")
  );

// The staff route, not the guest one: the guest route requires the
// conversation's own token, which only the guest's browser holds.
export const getConversation = (hotelId: number, id: number) =>
  request<Conversation>(
    "/api/receptionist/staff/conversations/" + id + "?hotel_id=" + hotelId
  );

export const setConversationStatus = (
  hotelId: number,
  id: number,
  status: ConversationStatus,
  resolution?: Resolution
) =>
  request<Conversation>("/api/receptionist/staff/conversations/" + id, {
    method: "PATCH",
    body: JSON.stringify({ hotel_id: hotelId, status, resolution: resolution ?? null }),
  });

export const sendStaffMessage = (hotelId: number, id: number, content: string) =>
  request<Conversation>(
    "/api/receptionist/staff/conversations/" + id + "/messages",
    { method: "POST", body: JSON.stringify({ hotel_id: hotelId, content }) }
  );

/** Take the conversation over: the AI stops answering this guest. */
export const takeOver = (hotelId: number, id: number) =>
  request<Conversation>(
    "/api/receptionist/staff/conversations/" + id + "/take-over",
    { method: "POST", body: JSON.stringify({ hotel_id: hotelId }) }
  );

/** Hand the conversation back: the AI answers the guest's next message. */
export const handBack = (hotelId: number, id: number) =>
  request<Conversation>(
    "/api/receptionist/staff/conversations/" + id + "/hand-back",
    { method: "POST", body: JSON.stringify({ hotel_id: hotelId }) }
  );

export const listInquiries = (hotelId: number, status?: string) =>
  request<BookingInquiry[]>(
    "/api/receptionist/staff/booking-inquiries" + q(hotelId, status)
  );

export const setInquiryStatus = (
  hotelId: number,
  id: number,
  status: InquiryStatus
) =>
  request<BookingInquiry>(
    "/api/receptionist/staff/booking-inquiries/" + id,
    { method: "PATCH", body: JSON.stringify({ hotel_id: hotelId, status }) }
  );

export const getKnowledgeHealth = (hotelId: number) =>
  request<KnowledgeHealth>(
    "/api/receptionist/staff/knowledge/health?hotel_id=" + hotelId
  );

// --- knowledge base editor (US-6) ------------------------------------------

/** "policy" is absent on purpose: those documents are generated from Setup. */
export type EditableSourceType = "faq" | "amenity" | "upload";
export type SourceType = EditableSourceType | "policy";

export const EDITABLE_SOURCE_TYPES: { value: EditableSourceType; label: string }[] = [
  { value: "faq", label: "FAQ" },
  { value: "amenity", label: "Amenity / service" },
  { value: "upload", label: "Other" },
];

export interface KnowledgeDocument {
  id: number;
  hotel_id: number;
  title: string;
  source_type: SourceType;
  created_at: string;
  chunk_count: number;
  /** Generated from /setup and rebuilt on every save there - read-only here. */
  managed_by_setup: boolean;
}

export interface KnowledgeDocumentDetail extends KnowledgeDocument {
  raw_content: string;
}

export interface KnowledgeWarning {
  code: string;
  severity: "high" | "low";
  message: string;
}

export interface IngestResult {
  document_id: number;
  title: string;
  chunks_created: number;
  warnings: KnowledgeWarning[];
}

export interface DocumentDraft {
  title: string;
  source_type: EditableSourceType;
  raw_content: string;
}

export interface SearchHit {
  chunk_id: number;
  document_id: number;
  document_title: string;
  source_type: string;
  chunk_text: string;
  score: number;
}

export const listDocuments = (hotelId: number) =>
  request<KnowledgeDocument[]>(
    "/api/receptionist/knowledge/documents?hotel_id=" + hotelId
  );

export const getDocument = (id: number) =>
  request<KnowledgeDocumentDetail>("/api/receptionist/knowledge/documents/" + id);

export const createDocument = (hotelId: number, draft: DocumentDraft) =>
  request<IngestResult>("/api/receptionist/knowledge/documents", {
    method: "POST",
    body: JSON.stringify({ hotel_id: hotelId, ...draft }),
  });

export const updateDocument = (hotelId: number, id: number, draft: DocumentDraft) =>
  request<IngestResult>("/api/receptionist/knowledge/documents/" + id, {
    method: "PUT",
    body: JSON.stringify({ hotel_id: hotelId, ...draft }),
  });

export async function deleteDocument(id: number): Promise<void> {
  await request<void>("/api/receptionist/knowledge/documents/" + id, {
    method: "DELETE",
  });
}

export const searchKnowledge = (hotelId: number, query: string) =>
  request<{ hits: SearchHit[] }>("/api/receptionist/knowledge/search", {
    method: "POST",
    body: JSON.stringify({ hotel_id: hotelId, query, limit: 3 }),
  });

// --- staff assist ---------------------------------------------------------

export interface AssistResult {
  query: string;
  /** The English actually searched (Nepali is translated or glossed). */
  searched: string;
  language: string;
  hits: SearchHit[];
  rooms: { name: string; rate: number; max_guests: number; rooms: number | null }[];
  policies: { category: string; text: string }[];
  currency: string;
}

export const assist = (hotelId: number, query: string) =>
  request<AssistResult>("/api/receptionist/staff/assist", {
    method: "POST",
    body: JSON.stringify({ hotel_id: hotelId, query }),
  });

// --- analytics (US-9) -------------------------------------------------------

export interface Analytics {
  days: number;
  conversations: number;
  escalated: number;
  handled_without_staff: number;
  /** null when there were no conversations - never shown as 0%. */
  escalation_rate: number | null;
  resolution_rate: number | null;
  volume: { day: string; conversations: number }[];
  cost_total: number | null;
  cost_per_conversation: number | null;
  ai_calls: number;
  ai_calls_unpriced: number;
  refusals: number;
  refused_questions: { question: string; times: number; last_asked: string }[];
  /** Capture: enquiries the hotel would otherwise have missed. */
  enquiries: number;
  after_hours: number;
  bookings: number;
  fast_replies: number;
  fast_reply_rate: number | null;
  /** The front desk hours "after hours" is measured against, e.g. 09:00-18:00. */
  business_hours: string;
}

export const getAnalytics = (hotelId: number, days: number) =>
  request<Analytics>(
    "/api/receptionist/staff/analytics?hotel_id=" + hotelId + "&days=" + days
  );

// --- audit log ---------------------------------------------------------------

export interface AuditEntry {
  id: number;
  actor_email: string;
  action: string;
  target_table: string;
  target_id: number | null;
  ip: string | null;
  created_at: string;
}

/** Who has opened this guest data. Narrow to one transcript with conversationId. */
export const getAudit = (hotelId: number, conversationId?: number) =>
  request<AuditEntry[]>(
    "/api/receptionist/staff/audit?hotel_id=" + hotelId +
      (conversationId ? "&conversation_id=" + conversationId : "")
  );

export const getDegradation = (hotelId: number) =>
  request<Degradation>(
    "/api/receptionist/staff/degradation?hotel_id=" + hotelId
  );

/**
 * Download booking inquiries as CSV (US-8).
 *
 * Fetched as a blob rather than linked with <a href>: the request needs
 * the Authorization header, and a plain navigation cannot carry one. The
 * object URL is revoked immediately - leaving it alive pins the whole file
 * in memory for the life of the tab.
 */
export async function downloadInquiriesCsv(hotelId: number, status?: string) {
  const res = await fetch(
    BASE + "/api/receptionist/staff/booking-inquiries.csv" + q(hotelId, status),
    { credentials: "include" }
  );

  if (!res.ok) {
    const body = await res.json().catch(() => null);
    const detail = (body as { detail?: unknown } | null)?.detail;
    throw new StaffApiError(
      typeof detail === "string" ? detail : "Export failed (" + res.status + ").",
      res.status
    );
  }

  // The server names the file; fall back only if the header is missing.
  const disposition = res.headers.get("Content-Disposition") || "";
  const match = disposition.match(/filename="?([^"]+)"?/);
  const name = match ? match[1] : "booking-inquiries.csv";

  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
