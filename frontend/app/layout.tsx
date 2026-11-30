import type { Metadata } from "next";

import "./globals.css";

export const metadata: Metadata = {
  // Each section sets its own title ("Staff dashboard"), shown as
  // "Staff dashboard · Guestfold". The guest widget opts out with an
  // absolute title: it carries the hotel's identity, not ours.
  title: { default: "Guestfold", template: "%s · Guestfold" },
  description:
    "Guestfold: an AI receptionist for independent hotels, by AnimythStudios",
  authors: [{ name: "AnimythStudios", url: "https://github.com/AnimythStudiosDigital" }],
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      {/* Browser extensions inject attributes into <body> before React
          hydrates, which React reports as a mismatch. This suppresses
          that warning for this element's attributes only, one level
          deep - it does not hide hydration bugs in our own components. */}
      <body suppressHydrationWarning>{children}</body>
    </html>
  );
}
