"use client";

import { useCallback, useEffect, useState } from "react";

import { DegradationBanner } from "@/components/receptionist/DegradationBanner";
import { AnalyticsPanel } from "@/components/receptionist/AnalyticsPanel";
import { EmbedSnippet } from "@/components/receptionist/EmbedSnippet";
import { StatusPill } from "@/components/receptionist/StatusPill";
import { SessionExpired } from "@/components/receptionist/SessionExpired";
import { StaffBar } from "@/components/receptionist/StaffBar";
import { Button } from "@/components/ui/Button";
import { useStaffSession } from "@/lib/session";
import { Section } from "@/components/ui/Section";
import { nightsBetween, shortDate, shortDateTime } from "@/lib/format";
import {
  QUEUES,
  RESOLUTIONS,
  INQUIRY_STATUSES,
  StaffApiError,
  getDegradation,
  getKnowledgeHealth,
  getMetrics,
  listConversations,
  type Queue,
  downloadInquiriesCsv,
  listInquiries,
  setInquiryStatus,
  type BookingInquiry,
  type ConversationSummary,
  type Degradation,
  type InquiryStatus,
  type KnowledgeHealth,
  type Metrics,
} from "@/lib/staff";


// Polling rather than WebSocket, per the slice decision. Paused while the
// tab is hidden so a dashboard left open overnight is not hammering the API.
const POLL_MS = 5000;

export default function StaffDashboard() {
  // Resolved from the session token, so a staff member sees their own
  // property rather than whatever NEXT_PUBLIC_WIDGET_HOTEL_ID was built
  // with. Safe during SSR (falls back), because every fetch below runs in
  // an effect after hydration and no markup depends on it.
  const hotelId = useStaffSession().hotelId;

  const [metrics, setMetrics] = useState<Metrics | null>(null);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [inquiries, setInquiries] = useState<BookingInquiry[]>([]);
  const [health, setHealth] = useState<KnowledgeHealth | null>(null);
  const [degradation, setDegradation] = useState<Degradation | null>(null);
  // The working view: what needs a person now.
  const [queue, setQueue] = useState<Queue>("needs_you");
  const [authError, setAuthError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [exporting, setExporting] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [m, c, i, h, d] = await Promise.all([
        getMetrics(hotelId),
        listConversations(hotelId, queue),
        listInquiries(hotelId),
        getKnowledgeHealth(hotelId),
        getDegradation(hotelId),
      ]);
      setMetrics(m);
      setConversations(c);
      setInquiries(i);
      setHealth(h);
      setDegradation(d);
      setAuthError(null);
      setError(null);
    } catch (err) {
      if (err instanceof StaffApiError && err.isAuthProblem) {
        setAuthError(err.message);
      } else {
        setError(err instanceof Error ? err.message : "Could not load data.");
      }
    } finally {
      setLoaded(true);
    }
  }, [queue, hotelId]);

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
    const onVisibility = () => {
      if (document.hidden) {
        stop();
      } else {
        refresh();
        start();
      }
    };

    if (!document.hidden) start();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      stop();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [refresh]);

  async function changeInquiry(id: number, status: InquiryStatus) {
    // Optimistic: the dropdown should not feel laggy. A failure refetches
    // and the real value snaps back.
    setInquiries((prev) =>
      prev.map((q) => (q.id === id ? { ...q, status } : q))
    );
    try {
      await setInquiryStatus(hotelId, id, status);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update.");
    } finally {
      refresh();
    }
  }

  if (authError) return <SessionExpired message={authError} />;
  if (!loaded) return <p>Loading dashboard…</p>;

  return (
    <>
      <StaffBar />

      <div className="dash-head">
        <div>
          <h1 className="page-title">Staff dashboard</h1>
          <p className="page-sub">
            Updates every {POLL_MS / 1000}s while this tab is open.
          </p>
        </div>
        <div className="dash-links">
          <a className="nav-link" href="/staff/knowledge">
            Knowledge base →
          </a>
          <Button type="button" variant="link" onClick={refresh}>
            Refresh now
          </Button>
        </div>
      </div>

      {error && (
        <div className="banner banner-error" role="alert">
          {error}
        </div>
      )}

      {degradation && <DegradationBanner state={degradation} />}

      <div className="metrics">
        <Metric label="Conversations" value={metrics?.conversations_total ?? 0} />
        <Metric
          label="Escalated"
          value={metrics?.escalated ?? 0}
          alert={(metrics?.escalated ?? 0) > 0}
        />
        <Metric label="Resolved" value={metrics?.resolved ?? 0} />
        <Metric label="New inquiries" value={metrics?.inquiries_new ?? 0} />
      </div>

      <AnalyticsPanel hotelId={hotelId} />

      {health && health.issues.length > 0 && (
        <Section
          title="Knowledge base needs attention"
          hint={
            "Checked " + health.policies_checked + " policies and " +
            health.documents_checked + " documents. Entries the assistant " +
            "cannot answer from reliably are listed below."
          }
        >
          <div className="issue-list">
            {health.issues.map((issue, idx) => (
              <div
                key={issue.source + issue.source_id + issue.code + idx}
                className={"issue" + (issue.severity === "low" ? " issue-low" : "")}
              >
                <div className="issue-head">
                  <span className="issue-title">{issue.title}</span>
                  <span className="pill pill-new">{issue.source}</span>
                  {issue.severity === "high" && (
                    <span className="row-waiting">may cause wrong answers</span>
                  )}
                </div>
                <div>{issue.message}</div>
                <div className="issue-excerpt">currently: {issue.excerpt || "(empty)"}</div>
              </div>
            ))}
          </div>
          <p className="section-hint" style={{ marginTop: ".6rem" }}>
            <a href="/setup">Edit policies in resort setup →</a>
            {" · "}
            <a href="/staff/knowledge">Edit documents in the knowledge base →</a>
          </p>
        </Section>
      )}

      <Section
        title="Conversations"
        hint="Needs you: a guest is waiting on a person. Waiting on guest: you replied last. Done: closed, or answered by the AI alone."
      >
        <div className="filters" role="tablist" aria-label="Queue">
          {QUEUES.map(({ key, label }) => {
            const n = metrics ? metrics[key] : 0;
            return (
              <Button
                key={key}
                type="button"
                role="tab"
                aria-selected={queue === key}
                className={queue === key ? "btn-on" : undefined}
                onClick={() => setQueue(key)}
              >
                {label} ({n})
              </Button>
            );
          })}
        </div>

        {conversations.length === 0 ? (
          <p className="empty">
            {queue === "needs_you"
              ? "Nobody is waiting on you."
              : queue === "waiting_on_guest"
                ? "No conversation is waiting on a guest's reply."
                : "Nothing closed yet."}
          </p>
        ) : (
          <div className="rows">
            {conversations.map((c) => (
              <a
                key={c.id}
                className={"row-card" + (c.awaiting_staff ? " row-urgent" : "")}
                href={`/staff/conversations/${c.id}`}
              >
                <div className="row-top">
                  <span className="row-id">#{c.id}</span>
                  <StatusPill status={c.status} />
                  {c.awaiting_staff && (
                    <span className="row-waiting">waiting for staff</span>
                  )}
                  <span className="row-meta">
                    {c.channel} · {c.message_count} msg ·{" "}
                    {shortDateTime(c.last_message_at ?? c.started_at)}
                  </span>
                  {/* The row is the way to reply. Nothing said so: in guest
                      testing the list loaded 95 times and no conversation
                      was ever opened. */}
                  <span className="row-open">Open and reply →</span>
                </div>
                {c.queue === "done" && (
                  <div className="row-why">
                    {c.resolution
                      ? "Closed: " + RESOLUTIONS.find((r) => r.key === c.resolution)?.label
                      : "Answered by AI"}
                  </div>
                )}
                {c.escalation_reason && (
                  <div className="row-why">
                    Handed over automatically: {c.escalation_reason}
                  </div>
                )}
                {c.last_message_preview && (
                  <div className="row-preview">{c.last_message_preview}</div>
                )}
              </a>
            ))}
          </div>
        )}
      </Section>

      <Section
        title="Booking inquiries"
        hint="Collected automatically from guest conversations."
      >
        {inquiries.length > 0 && (
          <div className="filters">
            <Button
              type="button"
              disabled={exporting}
              onClick={async () => {
                setExporting(true);
                try {
                  await downloadInquiriesCsv(hotelId);
                } catch (err) {
                  setError(
                    err instanceof Error ? err.message : "Export failed."
                  );
                } finally {
                  setExporting(false);
                }
              }}
            >
              {exporting ? "Preparing…" : "Export CSV"}
            </Button>
            <span className="section-hint">
              Opens in Excel or Google Sheets. Includes the guest&apos;s own
              wording so a misread date is visible.
            </span>
          </div>
        )}

        {inquiries.length === 0 ? (
          <p className="empty">No booking inquiries yet.</p>
        ) : (
          <div className="tbl-wrap">
            <table className="tbl">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Check-in</th>
                  <th>Check-out</th>
                  <th>Nights</th>
                  <th>Guests</th>
                  <th>Room preference</th>
                  <th>Received</th>
                  <th>Status</th>
                  <th>Chat</th>
                </tr>
              </thead>
              <tbody>
                {inquiries.map((q) => (
                  <tr key={q.id}>
                    <td>{q.id}</td>
                    <td>{shortDate(q.check_in_date)}</td>
                    <td>{shortDate(q.check_out_date)}</td>
                    <td>{nightsBetween(q.check_in_date, q.check_out_date)}</td>
                    <td>{q.guest_count}</td>
                    <td>{q.room_type_preference || "—"}</td>
                    <td>{shortDateTime(q.created_at)}</td>
                    <td>
                      <select
                        value={q.status}
                        aria-label={`Status for inquiry ${q.id}`}
                        onChange={(e) =>
                          changeInquiry(q.id, e.target.value as InquiryStatus)
                        }
                      >
                        {INQUIRY_STATUSES.map((s) => (
                          <option key={s} value={s}>
                            {s}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td>
                      <a href={`/staff/conversations/${q.conversation_id}`}>
                        #{q.conversation_id}
                      </a>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <EmbedSnippet hotelId={hotelId} />
    </>
  );
}

function Metric({
  label,
  value,
  alert,
}: {
  label: string;
  value: number;
  alert?: boolean;
}) {
  return (
    <div className={"metric" + (alert ? " metric-alert" : "")}>
      <div className="metric-value">{value}</div>
      <div className="metric-label">{label}</div>
    </div>
  );
}
