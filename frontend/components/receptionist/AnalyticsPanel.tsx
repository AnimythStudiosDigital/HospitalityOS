"use client";

// US-9: is the assistant saving staff time?
//
// Definitions live in backend/app/modules/receptionist/services/analytics.py.
// The headline is "handled without staff": conversations that never needed a
// person, measured against the pilot's 60% workload-reduction goal.

import { useCallback, useEffect, useState } from "react";

import { Section } from "@/components/ui/Section";
import { getAnalytics, type Analytics } from "@/lib/staff";
import { shortDate, shortDateTime } from "@/lib/format";

const RANGES = [7, 30, 90];

function pct(rate: number | null): string {
  return rate === null ? "—" : Math.round(rate * 100) + "%";
}

function money(value: number | null): string {
  if (value === null) return "unknown";
  if (value === 0) return "0";
  return value < 0.01 ? value.toFixed(4) : value.toFixed(2);
}

export function AnalyticsPanel({ hotelId }: { hotelId: number }) {
  const [days, setDays] = useState(30);
  const [data, setData] = useState<Analytics | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await getAnalytics(hotelId, days));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load analytics.");
    }
  }, [hotelId, days]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <Section
      title="Is it saving staff time?"
      hint="Conversations started in the selected period. Handled without staff means a person was never brought in."
    >
      <div className="filters" role="group" aria-label="Period">
        {RANGES.map((r) => (
          <button
            key={r}
            type="button"
            className={"btn" + (days === r ? " btn-on" : "")}
            aria-pressed={days === r}
            onClick={() => setDays(r)}
          >
            Last {r} days
          </button>
        ))}
      </div>

      {error && (
        <div className="banner banner-error" role="alert">
          {error}
        </div>
      )}

      {data && (
        <>
          <div className="metrics">
            <Tile
              label="Handled without staff"
              value={pct(data.resolution_rate)}
              sub={`${data.handled_without_staff} of ${data.conversations}`}
            />
            <Tile
              label="Needed a person"
              value={pct(data.escalation_rate)}
              sub={`${data.escalated} of ${data.conversations}`}
            />
            <Tile label="Conversations" value={String(data.conversations)} sub={`${data.days} days`} />
            <Tile
              label="AI cost per conversation"
              value={money(data.cost_per_conversation)}
              sub={
                data.ai_calls_unpriced > 0
                  ? `${data.ai_calls_unpriced} of ${data.ai_calls} calls unpriced`
                  : "provider currency"
              }
            />
          </div>

          <VolumeChart volume={data.volume} />

          <h3 className="analytics-sub">
            Questions it could not answer
            <span className="row-meta"> {data.refusals} refusals</span>
          </h3>
          {data.refused_questions.length === 0 ? (
            <p className="empty">
              No refusals in this period. Only the assistant&apos;s explicit
              &ldquo;I do not have that information&rdquo; counts here; without an
              AI model, unsure answers come as &ldquo;the closest information I
              have&rdquo; and are not listed.
            </p>
          ) : (
            <>
              <ol className="refused-list">
                {data.refused_questions.map((q) => (
                  <li key={q.question}>
                    <span className="refused-q">{q.question}</span>
                    <span className="row-meta">
                      {q.times}× · last {shortDateTime(q.last_asked)}
                    </span>
                  </li>
                ))}
              </ol>
              <p className="section-hint">
                Each of these is a gap in what the assistant knows.{" "}
                <a href="/staff/knowledge">Add the answer in the knowledge base →</a>
              </p>
            </>
          )}
        </>
      )}
    </Section>
  );
}

function Tile({ label, value, sub }: { label: string; value: string; sub: string }) {
  return (
    <div className="metric">
      <div className="metric-value">{value}</div>
      <div className="metric-label">{label}</div>
      <div className="metric-sub">{sub}</div>
    </div>
  );
}

/** Conversations per day. One series, so no legend: the heading names it. */
function VolumeChart({ volume }: { volume: Analytics["volume"] }) {
  const [hover, setHover] = useState<number | null>(null);
  const max = Math.max(1, ...volume.map((d) => d.conversations));
  const total = volume.reduce((sum, d) => sum + d.conversations, 0);

  return (
    <figure className="volume">
      <figcaption className="analytics-sub">
        Conversations per day
        <span className="row-meta"> peak {max === 1 && total === 0 ? 0 : max}</span>
      </figcaption>
      <div className="volume-plot" onMouseLeave={() => setHover(null)}>
        {volume.map((d, i) => (
          <div
            key={d.day}
            className="volume-slot"
            onMouseEnter={() => setHover(i)}
            onFocus={() => setHover(i)}
            tabIndex={0}
            aria-label={`${shortDate(d.day)}: ${d.conversations} conversations`}
          >
            <div
              className={"volume-bar" + (hover === i ? " volume-bar-on" : "")}
              style={{ height: `${(d.conversations / max) * 100}%` }}
            />
          </div>
        ))}
        {hover !== null && (
          <div
            className="volume-tip"
            role="status"
            style={{ left: `${((hover + 0.5) / volume.length) * 100}%` }}
          >
            <strong>{volume[hover].conversations}</strong> · {shortDate(volume[hover].day)}
          </div>
        )}
      </div>
      <div className="volume-axis">
        <span>{shortDate(volume[0].day)}</span>
        <span>{shortDate(volume[volume.length - 1].day)}</span>
      </div>
      <details className="volume-table">
        <summary>Show as a table</summary>
        <table className="tbl">
          <thead>
            <tr>
              <th>Day</th>
              <th>Conversations</th>
            </tr>
          </thead>
          <tbody>
            {volume.map((d) => (
              <tr key={d.day}>
                <td>{shortDate(d.day)}</td>
                <td>{d.conversations}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}
