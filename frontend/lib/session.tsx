"use client";

// Who is signed in, asked of the server once per page load.
//
// The session cookie is httpOnly, so the browser will not let this code
// read it - which is the point. The API decodes it and answers
// GET /api/auth/me; pages under /staff read the answer from this context.

import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { usePathname } from "next/navigation";

import { SessionExpired } from "@/components/receptionist/SessionExpired";
import { AuthError, fetchSession, type Session } from "./auth";

// For a cross-tenant platform admin, whose session names no hotel.
const FALLBACK_HOTEL_ID = Number(process.env.NEXT_PUBLIC_WIDGET_HOTEL_ID || "1");

export interface StaffSession extends Session {
  /** The property this person works on - theirs, or the fallback for an admin. */
  hotelId: number;
}

const Context = createContext<StaffSession | null>(null);

/** The signed-in staff member. Only usable inside <StaffSessionGate>. */
export function useStaffSession(): StaffSession {
  const session = useContext(Context);
  if (!session) throw new Error("useStaffSession outside StaffSessionGate");
  return session;
}

/** Renders its children only once the server confirms who is signed in. */
export function StaffSessionGate({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const isLogin = pathname === "/staff/login";
  const [session, setSession] = useState<StaffSession | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (isLogin) return;
    let cancelled = false;
    fetchSession()
      .then((s) => {
        if (cancelled) return;
        setSession({ ...s, hotelId: s.hotel_id ?? FALLBACK_HOTEL_ID });
      })
      .catch((err) => {
        if (cancelled) return;
        setError(
          err instanceof AuthError ? err.message : "Could not confirm your session."
        );
      });
    return () => {
      cancelled = true;
    };
  }, [isLogin]);

  if (isLogin) return <>{children}</>;
  if (error) return <SessionExpired message={error} />;
  if (!session) return <p>Loading…</p>;
  return <Context.Provider value={session}>{children}</Context.Provider>;
}
