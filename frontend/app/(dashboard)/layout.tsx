import type { ReactNode } from "react";

/**
 * Shared staff dashboard shell: the page, and who makes it.
 *
 * The footer lives here rather than in the root layout so the guest widget
 * - the hotel's own face to its guests - carries no vendor branding.
 */
export default function DashboardLayout({ children }: { children: ReactNode }) {
  return (
    <div className="shell">
      {children}
      <footer className="app-footer">
        HospitalityOS · an{" "}
        <a href="https://github.com/AnimythStudiosDigital" target="_blank" rel="noreferrer">
          AnimythStudios
        </a>{" "}
        product
      </footer>
    </div>
  );
}
