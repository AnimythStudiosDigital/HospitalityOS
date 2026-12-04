"use client";

// Staff assist: the hotel's own knowledge beside the reply box.
//
// The same search the guest chat uses, pointed at staff. A receptionist who
// has never worked at the property answers from here: the passages for the
// guest's question (prefilled with their latest message, in Nepali too -
// the server translates or glosses it as the chat does), and the setup
// facts pinned underneath. "Insert" puts a passage into the reply to edit.

import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/Button";
import { assist, type AssistResult } from "@/lib/staff";

export function AssistPanel({
  hotelId,
  question,
  onInsert,
}: {
  hotelId: number;
  /** The guest's latest message; the search follows it until edited. */
  question: string;
  onInsert: (text: string) => void;
}) {
  const [query, setQuery] = useState(question);
  const [edited, setEdited] = useState(false);
  const [result, setResult] = useState<AssistResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = useCallback(
    async (q: string) => {
      if (!q.trim()) return;
      setBusy(true);
      try {
        setResult(await assist(hotelId, q.trim()));
        setError(null);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Could not search.");
      } finally {
        setBusy(false);
      }
    },
    [hotelId]
  );

  // A new guest message re-runs the search - unless staff typed their own.
  useEffect(() => {
    if (edited || !question) return;
    setQuery(question);
    run(question);
  }, [question, edited, run]);

  return (
    <aside className="assist" aria-label="Hotel knowledge">
      <h2 className="assist-title">Hotel knowledge</h2>
      <p className="assist-hint">
        Search what the hotel has written down. Insert a passage, then edit it.
      </p>
      <form
        className="assist-search"
        onSubmit={(e) => {
          e.preventDefault();
          run(query);
        }}
      >
        <input
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setEdited(true);
          }}
          placeholder="e.g. late check-out, airport pickup"
          aria-label="Search the hotel's knowledge"
        />
        <Button type="submit" disabled={busy || !query.trim()}>
          {busy ? "…" : "Search"}
        </Button>
      </form>
      {edited && question && (
        <button
          type="button"
          className="btn-link assist-reset"
          onClick={() => setEdited(false)}
        >
          Back to the guest&apos;s question
        </button>
      )}
      {error && <p className="banner banner-error">{error}</p>}

      {result && result.searched !== result.query && (
        <p className="assist-searched">Searched as: {result.searched}</p>
      )}
      {result && result.hits.length === 0 && (
        <p className="empty">Nothing in the hotel&apos;s knowledge matches.</p>
      )}
      {result?.hits.map((h) => (
        <div key={h.chunk_id} className="assist-hit">
          <div className="assist-source">{h.document_title}</div>
          <p>{h.chunk_text}</p>
          <Button type="button" onClick={() => onInsert(h.chunk_text)}>
            Insert
          </Button>
        </div>
      ))}

      {result && result.rooms.length > 0 && (
        <details className="assist-facts" open>
          <summary>Rooms and rates</summary>
          <table>
            <tbody>
              {result.rooms.map((r) => (
                <tr key={r.name}>
                  <td>{r.name}</td>
                  <td>
                    {result.currency} {r.rate.toLocaleString()}
                  </td>
                  <td>up to {r.max_guests}</td>
                  {r.rooms !== null && <td>{r.rooms} rooms</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
      {result && result.policies.length > 0 && (
        <details className="assist-facts">
          <summary>Policies</summary>
          {result.policies.map((p) => (
            <p key={p.category}>
              <strong>{p.category.replace(/_/g, " ")}:</strong> {p.text}
            </p>
          ))}
        </details>
      )}
    </aside>
  );
}
