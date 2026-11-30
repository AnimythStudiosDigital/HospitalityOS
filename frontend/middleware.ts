// Route guard for /staff and /setup.
//
// WHAT THIS IS: a redirect, so a signed-out person lands on the login page
// instead of watching a dashboard shell render and then error.
//
// WHAT THIS IS NOT: the security boundary. It checks that a cookie exists
// and has not expired. It does NOT verify the signature, because doing so
// would mean putting JWT_SECRET in the frontend container, widening the
// blast radius of the one value that makes every token forgeable.
//
// So a hand-written cookie with a future `exp` gets past this file and sees
// an empty dashboard: every piece of data on it comes from the API, and the
// API verifies the signature on every request. Middleware decides which
// screen to show. The backend decides what data exists.

import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";

const COOKIE_NAME = "hos_staff_session";
const LOGIN_PATH = "/staff/login";

/** Payload-only decode; see the note above on why there is no verification. */
function expiryOf(token: string): number | null {
  try {
    const payload = token.split(".")[1];
    if (!payload) return null;
    // Edge runtime has atob but not Buffer.
    const json = atob(payload.replace(/-/g, "+").replace(/_/g, "/"));
    const exp = (JSON.parse(json) as { exp?: unknown }).exp;
    return typeof exp === "number" ? exp : null;
  } catch {
    return null;
  }
}

// --- /widget: who may frame this hotel's chat -----------------------------
//
// Each hotel lists the websites allowed to embed its chat (Setup). The list
// is looked up per hotel and sent as that hotel's CSP frame-ancestors. A
// static header could not do this: it would be one answer for every hotel.
//
// Fails CLOSED to 'self' if the lookup fails. The widget cannot work
// without the API anyway, so this costs nothing a guest would notice, and
// it never turns a hotel's restriction into "any site" by accident.

// Server-side only: the backend's address inside the deployment network
// (http://backend:8000 in production, set as a build arg), else the
// public API URL in dev, else this origin.
const POLICY_API =
  process.env.INTERNAL_API_URL || process.env.NEXT_PUBLIC_API_URL || "";
const POLICY_TTL_MS = 60_000;
const FAILURE_TTL_MS = 10_000;
const policyCache = new Map<string, { value: string; until: number }>();

async function frameAncestors(hotel: string, origin: string): Promise<string> {
  const cached = policyCache.get(hotel);
  if (cached && cached.until > Date.now()) return cached.value;
  let value = "'self'";
  let ttl = FAILURE_TTL_MS;
  try {
    const res = await fetch(
      `${POLICY_API || origin}/api/receptionist/embed-policy/${hotel}`,
      { cache: "no-store" }
    );
    if (res.ok) {
      const body = (await res.json()) as { frame_ancestors?: unknown };
      // The backend validated every entry; this only refuses anything that
      // could end the directive, in case the two ever disagree.
      if (typeof body.frame_ancestors === "string" && !/[;,\n]/.test(body.frame_ancestors)) {
        value = body.frame_ancestors;
        ttl = POLICY_TTL_MS;
      }
    }
  } catch {
    /* fall through to 'self' */
  }
  policyCache.set(hotel, { value, until: Date.now() + ttl });
  return value;
}

async function widget(request: NextRequest) {
  const raw = request.nextUrl.searchParams.get("hotel") ?? "";
  const hotel = /^[1-9]\d{0,9}$/.test(raw)
    ? raw
    : process.env.NEXT_PUBLIC_WIDGET_HOTEL_ID || "1";
  const response = NextResponse.next();
  response.headers.set(
    "Content-Security-Policy",
    `frame-ancestors ${await frameAncestors(hotel, request.nextUrl.origin)}`
  );
  return response;
}

export async function middleware(request: NextRequest) {
  const { pathname, search } = request.nextUrl;
  if (pathname === "/widget") return widget(request);

  const token = request.cookies.get(COOKIE_NAME)?.value ?? "";
  const exp = token ? expiryOf(token) : null;
  const signedIn = exp !== null && exp * 1000 > Date.now();

  // Already signed in and heading for the login page: send them on.
  if (pathname === LOGIN_PATH) {
    if (signedIn) {
      return NextResponse.redirect(new URL("/staff", request.url));
    }
    return NextResponse.next();
  }

  if (signedIn) return NextResponse.next();

  // Carry the destination so sign-in returns to the page they wanted
  // rather than dumping everyone on the queue.
  const login = new URL(LOGIN_PATH, request.url);
  login.searchParams.set("next", pathname + search);

  const response = NextResponse.redirect(login);
  // An expired cookie would otherwise sit there causing a redirect on
  // every navigation until it is manually cleared.
  if (token) response.cookies.delete(COOKIE_NAME);
  return response;
}

export const config = {
  // /staff and /setup, and everything under them. /setup edits the rates
  // and policies the assistant quotes to guests, and its API now requires
  // a staff session (R1), so a signed-out visitor is sent to log in rather
  // than shown a form whose every save would fail. /widget is the guest
  // chat and must stay public.
  // /widget is here only for its per-hotel frame-ancestors header; it is
  // never gated.
  matcher: ["/staff", "/staff/:path*", "/setup", "/setup/:path*", "/widget"],
};
