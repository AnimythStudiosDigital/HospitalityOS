import type { Metadata } from "next";
import type { ReactNode } from "react";

import { StaffSessionGate } from "@/lib/session";

// A string title here would stop the root "%s · Guestfold" template from
// reaching the pages below (/staff/knowledge showed just "Knowledge base"),
// so this segment carries the template on itself.
export const metadata: Metadata = {
  title: { absolute: "Staff dashboard · Guestfold", template: "%s · Guestfold" },
};

export default function Layout({ children }: { children: ReactNode }) {
  return <StaffSessionGate>{children}</StaffSessionGate>;
}
