"use client";

import { useEffect, useState } from "react";

import { Button } from "@/components/ui/Button";
import { Section } from "@/components/ui/Section";

/**
 * The one line a hotel pastes into its own website (public/embed.js).
 *
 * Built from this page's own origin, so it is right on whatever domain the
 * dashboard is deployed to without a setting to keep in sync. Read after
 * mount: there is no `window` during the static render.
 */
export function EmbedSnippet({ hotelId }: { hotelId: number }) {
  const [origin, setOrigin] = useState("");
  const [copied, setCopied] = useState(false);

  useEffect(() => setOrigin(window.location.origin), []);

  if (!origin) return null;

  const snippet = `<script src="${origin}/embed.js" data-hotel-id="${hotelId}" async></script>`;
  const preview = `${origin}/widget?hotel=${hotelId}`;

  async function copy() {
    try {
      await navigator.clipboard.writeText(snippet);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard blocked (http, or a permissions policy): the text is
      // selectable, so select-and-copy still works.
      setCopied(false);
    }
  }

  return (
    <Section
      title="Put the assistant on your website"
      hint="Paste this line just before </body> on every page of your site. A chat button appears in the bottom corner; the conversation follows the guest from page to page."
    >
      <pre className="snippet" aria-label="Website snippet">
        {snippet}
      </pre>
      <div className="actions" style={{ marginTop: ".75rem" }}>
        <Button type="button" variant="primary" onClick={copy}>
          {copied ? "Copied" : "Copy snippet"}
        </Button>
        <a className="nav-link" href={preview} target="_blank" rel="noreferrer">
          Open the chat on its own page →
        </a>
      </div>
      <p className="section-hint" style={{ marginTop: ".75rem" }}>
        No website? Share the link above, or print it as a QR code for the
        rooms and reception.
      </p>
    </Section>
  );
}
