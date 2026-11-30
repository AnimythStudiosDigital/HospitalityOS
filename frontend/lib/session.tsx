"use client";

// Who is signed in, asked of the server once per page load.
//
// The session cookie is httpOnly, so the browser will not let this code
// read it - which is the point. The API decodes it and answers
// GET /api/auth/me; pages under /staff read the answer from this context.

import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { usePathname } from "next/navigation";

import { SessionExpired } from "@/components/receptionist/SessionExpired";
import { listHotels } from "./api";
import { AuthError, fetchSession, type Session } from "./auth";
import type { HotelSummary } from "./types";

// A platform admin's session names no hotel. They used to land on
// NEXT_PUBLIC_WIDGET_HOTEL_ID (hotel 1) every time, with no way to look at
// any other property; now they pick one, and the choice is remembered in
// this browser. Hotel staff are pinned to their own hotel by the server
// and never see the picker.
export const ADMIN_CHOICE_KEY = "guestfold.adminHotelId";

export interface StaffSession extends Session {
  /** The property on screen: theirs, or the one a platform admin picked. */
  hotelId: number;
  /** Every property, for a platform admin; empty for hotel staff. */
  hotels: HotelSummary[];
  /** Switch property. Only meaningful for a platform admin. */
  chooseHotel: (id: number) => void;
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
  const [session, setSession] = useState<Session | null>(null);
  const [hotels, setHotels] = useState<HotelSummary[]>([]);
  const [hotelId, setHotelId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (isLogin) return;
    let cancelled = false;
    fetchSession()
      .then(async (s) => {
        if (cancelled) return;
        if (s.hotel_id !== null) {
          setHotelId(s.hotel_id);
          setSession(s);
          return;
        }
        // Cross-tenant: offer every property, starting from the last one
        // this admin looked at in this browser.
        const all = await listHotels();
        if (cancelled) return;
        if (all.length === 0) {
          setError("There are no hotels yet. Create one in Setup.");
          return;
        }
        const remembered = Number(window.localStorage.getItem(ADMIN_CHOICE_KEY));
        setHotels(all);
        setHotelId(all.some((h) => h.id === remembered) ? remembered : all[0].id);
        setSession(s);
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
  if (!session || hotelId === null) return <p>Loading…</p>;

  const value: StaffSession = {
    ...session,
    hotelId,
    hotels,
    chooseHotel: (id: number) => {
      window.localStorage.setItem(ADMIN_CHOICE_KEY, String(id));
      setHotelId(id);
    },
  };
  // Keyed on the hotel, so switching remounts the page and nothing from
  // the previous property's state (open editor, filters) leaks across.
  return (
    <Context.Provider value={value}>
      <div key={hotelId} style={{ display: "contents" }}>{children}</div>
    </Context.Provider>
  );
}
