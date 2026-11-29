"use client";

// Knowledge base editor (US-6).
//
// Before this page, adding or fixing an FAQ meant curl. A hotel that cannot
// correct its own breakfast time stops trusting the assistant, so this is
// the screen that lets staff run it without a developer.
//
// Two kinds of document, deliberately treated differently:
//   * ones staff write here (FAQ, amenities, anything else) - fully editable
//   * ones generated from /setup (policies, room rates) - read-only here,
//     because Setup rebuilds them on every save and an edit made here would
//     silently vanish. They link to Setup instead.

import { useCallback, useEffect, useState } from "react";

import { SessionExpired } from "@/components/receptionist/SessionExpired";
import { StaffBar } from "@/components/receptionist/StaffBar";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Section } from "@/components/ui/Section";
import { currentHotelId } from "@/lib/auth";
import { shortDateTime } from "@/lib/format";
import {
  EDITABLE_SOURCE_TYPES,
  StaffApiError,
  createDocument,
  deleteDocument,
  getDocument,
  listDocuments,
  searchKnowledge,
  updateDocument,
  type DocumentDraft,
  type KnowledgeDocument,
  type KnowledgeDocumentDetail,
  type KnowledgeWarning,
  type SearchHit,
} from "@/lib/staff";

const FALLBACK_HOTEL_ID = Number(process.env.NEXT_PUBLIC_WIDGET_HOTEL_ID || "1");

const EMPTY_DRAFT: DocumentDraft = { title: "", source_type: "faq", raw_content: "" };

const TYPE_LABEL: Record<string, string> = {
  faq: "FAQ",
  amenity: "Amenity",
  upload: "Other",
  policy: "From Setup",
};

/** What the editor panel is showing. */
type Editing =
  | { kind: "none" }
  | { kind: "new" }
  | { kind: "existing"; doc: KnowledgeDocumentDetail };

export default function KnowledgePage() {
  const hotelId = currentHotelId(FALLBACK_HOTEL_ID);

  const [docs, setDocs] = useState<KnowledgeDocument[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [editing, setEditing] = useState<Editing>({ kind: "none" });
  const [draft, setDraft] = useState<DocumentDraft>(EMPTY_DRAFT);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState<{ title: string; warnings: KnowledgeWarning[] } | null>(
    null
  );

  const handleError = useCallback((err: unknown, fallback: string) => {
    if (err instanceof StaffApiError && err.isAuthProblem) {
      setAuthError(err.message);
    } else {
      setError(err instanceof Error ? err.message : fallback);
    }
  }, []);

  const refresh = useCallback(async () => {
    try {
      setDocs(await listDocuments(hotelId));
      setAuthError(null);
    } catch (err) {
      handleError(err, "Could not load the knowledge base.");
    } finally {
      setLoaded(true);
    }
  }, [hotelId, handleError]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  // Unsaved text is the one thing on this page worth guarding.
  const original: DocumentDraft =
    editing.kind === "existing"
      ? {
          title: editing.doc.title,
          source_type:
            editing.doc.source_type === "policy" ? "faq" : editing.doc.source_type,
          raw_content: editing.doc.raw_content,
        }
      : EMPTY_DRAFT;
  const dirty =
    editing.kind !== "none" &&
    !(editing.kind === "existing" && editing.doc.managed_by_setup) &&
    (draft.title !== original.title ||
      draft.source_type !== original.source_type ||
      draft.raw_content !== original.raw_content);

  function confirmDiscard(): boolean {
    return !dirty || window.confirm("Discard your unsaved changes?");
  }

  async function open(doc: KnowledgeDocument) {
    if (!confirmDiscard()) return;
    setError(null);
    setSaved(null);
    try {
      const full = await getDocument(doc.id);
      setEditing({ kind: "existing", doc: full });
      setDraft({
        title: full.title,
        source_type: full.source_type === "policy" ? "faq" : full.source_type,
        raw_content: full.raw_content,
      });
    } catch (err) {
      handleError(err, "Could not open the document.");
    }
  }

  function startNew() {
    if (!confirmDiscard()) return;
    setError(null);
    setSaved(null);
    setEditing({ kind: "new" });
    setDraft(EMPTY_DRAFT);
  }

  function close() {
    if (!confirmDiscard()) return;
    setEditing({ kind: "none" });
  }

  async function save(ev: React.FormEvent) {
    ev.preventDefault();
    if (saving || editing.kind === "none") return;
    if (!draft.title.trim() || !draft.raw_content.trim()) {
      setError("A title and some text are both needed.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const clean = {
        ...draft,
        title: draft.title.trim(),
        raw_content: draft.raw_content.trim(),
      };
      const result =
        editing.kind === "new"
          ? await createDocument(hotelId, clean)
          : await updateDocument(hotelId, editing.doc.id, clean);
      setSaved({ title: result.title, warnings: result.warnings });
      // Reopen from the server so "unsaved changes" resets to what is stored.
      const full = await getDocument(result.document_id);
      setEditing({ kind: "existing", doc: full });
      setDraft({
        title: full.title,
        source_type: full.source_type === "policy" ? "faq" : full.source_type,
        raw_content: full.raw_content,
      });
      await refresh();
    } catch (err) {
      handleError(err, "Could not save.");
    } finally {
      setSaving(false);
    }
  }

  async function remove() {
    if (editing.kind !== "existing") return;
    const ok = window.confirm(
      `Delete "${editing.doc.title}"? The assistant will stop answering from it immediately.`
    );
    if (!ok) return;
    try {
      await deleteDocument(editing.doc.id);
      setEditing({ kind: "none" });
      setSaved(null);
      await refresh();
    } catch (err) {
      handleError(err, "Could not delete.");
    }
  }

  if (authError) return <SessionExpired message={authError} />;
  if (!loaded) return <p>Loading knowledge base…</p>;

  const own = docs.filter((d) => !d.managed_by_setup);
  const fromSetup = docs.filter((d) => d.managed_by_setup);
  const selectedId = editing.kind === "existing" ? editing.doc.id : null;

  return (
    <>
      <StaffBar />

      <div className="dash-head">
        <div>
          <h1 className="page-title">Knowledge base</h1>
          <p className="page-sub">
            What the assistant answers guests from. A change reaches guests as
            soon as you save it.
          </p>
        </div>
        <a className="nav-link" href="/staff">
          ← Dashboard
        </a>
      </div>

      {error && (
        <div className="banner banner-error" role="alert">
          {error}
        </div>
      )}

      <TryAQuestion hotelId={hotelId} onError={handleError} />

      <Section
        title="Your documents"
        hint="FAQs, services, directions, house rules - anything a guest might ask that is not a room rate or a policy."
      >
        <div className="filters">
          <Button type="button" variant="primary" onClick={startNew}>
            Add a document
          </Button>
        </div>

        {own.length === 0 ? (
          <p className="empty">
            Nothing here yet. Start with the questions your front desk answers
            most often.
          </p>
        ) : (
          <DocList docs={own} selectedId={selectedId} onOpen={open} />
        )}
      </Section>

      {editing.kind !== "none" && (
        <Editor
          editing={editing}
          draft={draft}
          setDraft={setDraft}
          saving={saving}
          dirty={dirty}
          saved={saved}
          onSave={save}
          onClose={close}
          onDelete={remove}
        />
      )}

      <Section
        title="From Setup"
        hint="Generated from your rooms, rates and policies. Edit them in Setup and they update here automatically."
      >
        {fromSetup.length === 0 ? (
          <p className="empty">
            Nothing yet. <a href="/setup">Add rooms and policies in Setup →</a>
          </p>
        ) : (
          <DocList docs={fromSetup} selectedId={selectedId} onOpen={open} />
        )}
      </Section>
    </>
  );
}

function DocList({
  docs,
  selectedId,
  onOpen,
}: {
  docs: KnowledgeDocument[];
  selectedId: number | null;
  onOpen: (doc: KnowledgeDocument) => void;
}) {
  return (
    <div className="rows">
      {docs.map((d) => (
        <button
          key={d.id}
          type="button"
          className={"row-card doc-row" + (d.id === selectedId ? " doc-row-on" : "")}
          onClick={() => onOpen(d)}
          aria-pressed={d.id === selectedId}
        >
          <div className="row-top">
            <span className="doc-title">{d.title}</span>
            <span className="pill pill-new">{TYPE_LABEL[d.source_type] ?? d.source_type}</span>
            <span className="row-meta">
              {d.chunk_count} {d.chunk_count === 1 ? "passage" : "passages"} ·{" "}
              {shortDateTime(d.created_at)}
            </span>
          </div>
        </button>
      ))}
    </div>
  );
}

function Editor({
  editing,
  draft,
  setDraft,
  saving,
  dirty,
  saved,
  onSave,
  onClose,
  onDelete,
}: {
  editing: Exclude<Editing, { kind: "none" }>;
  draft: DocumentDraft;
  setDraft: (d: DocumentDraft) => void;
  saving: boolean;
  dirty: boolean;
  saved: { title: string; warnings: KnowledgeWarning[] } | null;
  onSave: (ev: React.FormEvent) => void;
  onClose: () => void;
  onDelete: () => void;
}) {
  if (editing.kind === "existing" && editing.doc.managed_by_setup) {
    return (
      <Section title={editing.doc.title} hint="Generated from Setup - read-only here.">
        <pre className="doc-readonly">{editing.doc.raw_content}</pre>
        <div className="actions">
          <a className="btn btn-primary" href="/setup">
            Edit in Setup
          </a>
          <Button type="button" onClick={onClose}>
            Close
          </Button>
        </div>
      </Section>
    );
  }

  const isNew = editing.kind === "new";

  return (
    <Section
      title={isNew ? "New document" : "Edit document"}
      hint="Write it the way you would say it to a guest. Put each topic in its own paragraph, with a blank line between - the assistant finds a paragraph, not a page."
    >
      {saved && !dirty && (
        <div
          className={"banner " + (saved.warnings.length ? "banner-degraded" : "banner-ok")}
          role="status"
        >
          <strong>Saved.</strong> Guests are now answered from “{saved.title}”.
          {saved.warnings.length > 0 && (
            <ul className="doc-warnings">
              {saved.warnings.map((w) => (
                <li key={w.code}>{w.message}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      <form onSubmit={onSave}>
        <div className="row-3">
          <Field label="Title" htmlFor="doc-title" required>
            <input
              id="doc-title"
              value={draft.title}
              maxLength={200}
              onChange={(e) => setDraft({ ...draft, title: e.target.value })}
              placeholder="e.g. Breakfast and dining"
            />
          </Field>
          <Field label="Type" htmlFor="doc-type">
            <select
              id="doc-type"
              value={draft.source_type}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  source_type: e.target.value as DocumentDraft["source_type"],
                })
              }
            >
              {EDITABLE_SOURCE_TYPES.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </select>
          </Field>
          <div />
        </div>

        <Field
          label="Text"
          htmlFor="doc-content"
          required
          hint="Exact times, prices and names. The assistant only says what is written here."
        >
          <textarea
            id="doc-content"
            className="doc-content"
            value={draft.raw_content}
            onChange={(e) => setDraft({ ...draft, raw_content: e.target.value })}
            placeholder={
              "Breakfast is served in the garden restaurant from 7:00 to 10:00 AM.\n\n" +
              "Room service is available from 7 AM to 10 PM. Dial 9 from your room."
            }
          />
        </Field>

        <div className="actions">
          <Button type="submit" variant="primary" disabled={saving || (!isNew && !dirty)}>
            {saving ? "Saving…" : isNew ? "Add to knowledge base" : "Save changes"}
          </Button>
          <Button type="button" onClick={onClose} disabled={saving}>
            {dirty ? "Cancel" : "Close"}
          </Button>
          {!isNew && (
            <Button type="button" variant="link" className="doc-delete" onClick={onDelete}>
              Delete
            </Button>
          )}
        </div>
      </form>
    </Section>
  );
}

/**
 * Ask what a guest would ask, see which passage the assistant would use.
 *
 * The fastest way for staff to find out whether a fix worked: type the
 * question, read the passage. Shows the closest passages, not the reply -
 * the reply is generated from these, so if the right passage is not here,
 * the right answer will not be either.
 */
function TryAQuestion({
  hotelId,
  onError,
}: {
  hotelId: number;
  onError: (err: unknown, fallback: string) => void;
}) {
  const [question, setQuestion] = useState("");
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [asked, setAsked] = useState("");
  const [busy, setBusy] = useState(false);

  async function ask(ev: React.FormEvent) {
    ev.preventDefault();
    const q = question.trim();
    if (!q || busy) return;
    setBusy(true);
    try {
      const res = await searchKnowledge(hotelId, q);
      setHits(res.hits);
      setAsked(q);
    } catch (err) {
      onError(err, "Could not search.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Section
      title="Try a question"
      hint="Ask what a guest would ask, and see which passage the assistant would answer from."
    >
      <form className="try-form" onSubmit={ask}>
        <input
          aria-label="A guest question"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="What time is breakfast?"
        />
        <Button type="submit" disabled={busy || !question.trim()}>
          {busy ? "Looking…" : "Look up"}
        </Button>
      </form>

      {hits !== null &&
        (hits.length === 0 ? (
          <p className="empty">
            Nothing matches “{asked}”. The assistant would say it does not know
            and offer a member of staff. Add a document that answers it.
          </p>
        ) : (
          <div className="rows try-hits">
            {hits.map((h, i) => (
              <div key={h.chunk_id} className="row-card">
                <div className="row-top">
                  <span className="doc-title">
                    {i === 0 ? "Best match: " : ""}
                    {h.document_title}
                  </span>
                  <span className="row-meta">match {Math.round(h.score * 100)}%</span>
                </div>
                <div className="row-preview">{h.chunk_text}</div>
              </div>
            ))}
          </div>
        ))}
    </Section>
  );
}
