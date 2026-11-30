// Staff session handling.
//
// The session is an httpOnly cookie set by the API at login. This code
// never sees the token: the browser attaches the cookie to API calls on
// its own (credentials: "include"), and "who is signed in" comes from
// GET /api/auth/me - see lib/session.tsx. Next.js middleware still reads
// the cookie, server-side, to decide which screen to show.
//
// It used to be JavaScript-readable so this file could build a Bearer
// header and decode the hotel id from it, which meant any XSS in the
// dashboard could steal a session. Once Traefik served the UI and the API
// from one origin, the reason for that was gone.
//
// NONE OF THIS IS THE SECURITY BOUNDARY. The backend verifies the
// signature on every request.

import { API_BASE } from "./apiBase";

const BASE = API_BASE;

export const COOKIE_NAME = "hos_staff_session";

export interface StaffUser {
  id: number;
  email: string;
  full_name: string | null;
  role: string;
  hotel_id: number | null;
  is_active: boolean;
  last_login_at: string | null;
}

export interface LoginResult {
  access_token: string;
  token_type: string;
  expires_at: string;
  user: StaffUser;
}

export class AuthError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

// --- API -----------------------------------------------------------------

export async function login(
  email: string,
  password: string
): Promise<LoginResult> {
  let res: Response;
  try {
    res = await fetch(BASE + "/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // The API sets the httpOnly session cookie on this response. In dev
      // the UI (:3000) and API (:8000) differ only by port, which is the
      // same site, so the browser keeps and sends it there too.
      credentials: "include",
      body: JSON.stringify({ email, password }),
    });
  } catch {
    throw new AuthError("Cannot reach the API. Is the backend running?", 0);
  }

  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = (body as { detail?: unknown } | null)?.detail;
    throw new AuthError(
      typeof detail === "string" ? detail : "Sign-in failed (" + res.status + ").",
      res.status
    );
  }

  return body as LoginResult;
}

/**
 * End the session. Only the server can clear an httpOnly cookie, so this is
 * a request, not a local delete; it resolves either way, and the caller then
 * navigates to the login page, where the server's word decides.
 */
export async function logout(): Promise<void> {
  try {
    await fetch(BASE + "/api/auth/logout", {
      method: "POST",
      credentials: "include",
    });
  } catch {
    /* offline: the cookie expires on its own; the API refuses it anyway */
  }
}

export interface Session {
  authenticated: boolean;
  method: string;
  user: StaffUser | null;
  hotel_id: number | null;
  role: string;
}

/** Ask the server who it thinks we are. Catches a token signed with a
 *  rotated secret, or one belonging to a since-deactivated account. */
export async function fetchSession(): Promise<Session> {
  const res = await fetch(BASE + "/api/auth/me", { credentials: "include" });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = (body as { detail?: unknown } | null)?.detail;
    throw new AuthError(
      typeof detail === "string" ? detail : "Not signed in.",
      res.status
    );
  }
  return body as Session;
}
