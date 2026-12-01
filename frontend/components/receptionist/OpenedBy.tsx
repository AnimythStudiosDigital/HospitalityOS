"use client";

import { useEffect, useState } from "react";

import { Section } from "@/components/ui/Section";
import { shortDateTime } from "@/lib/format";
import { getAudit, type AuditEntry } from "@/lib/staff";

/**
 * Who has opened this transcript (audit_logs). Loaded once, after the
 * transcript itself, so the viewer's own visit is already on the list.
 * Repeat visits within 15 minutes are one entry: the page polls.
 */
export function OpenedBy({ hotelId, conversationId }: { hotelId: number; conversationId: number }) {
  const [entries, setEntries] = useState<AuditEntry[] | null>(null);

  useEffect(() => {
    getAudit(hotelId, conversationId)
      .then(setEntries)
      .catch(() => setEntries(null));
  }, [hotelId, conversationId]);

  if (!entries) return null;
  return (
    <Section
      title="Opened by"
      hint="Every staff member who has read this guest's conversation. Repeat visits within 15 minutes count once."
    >
      <ul className="opened-by">
        {entries.map((e) => (
          <li key={e.id}>
            <span>{e.actor_email}</span>
            <span className="row-meta">{shortDateTime(e.created_at)}</span>
          </li>
        ))}
      </ul>
    </Section>
  );
}
