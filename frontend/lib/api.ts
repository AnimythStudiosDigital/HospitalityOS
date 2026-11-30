// Thin API client for the platform endpoints.
//
// The staff session token is attached to every call. The platform
// endpoints require it: a signed-in user sees and edits only their own
// property, and only a platform admin may create one. See the note at the
// top of backend/app/platform/api/routes.py.

import { API_BASE } from "./apiBase";
import type { HotelIn, HotelOut, HotelSummary } from "./types";
import { authHeader } from "./auth";

const BASE = API_BASE;

/** Field-level errors keyed by a dotted path, e.g. "room_types.0.base_rate". */
export type FieldErrors = Record<string, string>;

export class ApiError extends Error {
  fieldErrors: FieldErrors;
  constructor(message: string, fieldErrors: FieldErrors = {}) {
    super(message);
    this.fieldErrors = fieldErrors;
  }
}

interface ValidationItem {
  loc: (string | number)[];
  msg: string;
}

/** Turn FastAPI's 422 `detail` array into a flat map the form can render. */
function parseValidation(detail: ValidationItem[]): FieldErrors {
  const out: FieldErrors = {};
  for (const item of detail) {
    // drop the leading "body" segment
    const path = item.loc.slice(1).join(".");
    if (path && !out[path]) out[path] = item.msg;
  }
  return out;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      ...init,
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        ...authHeader(),
        ...(init?.headers || {}),
      },
    });
  } catch {
    throw new ApiError(
      `Cannot reach the API at ${BASE}. Is the backend running?`
    );
  }

  if (res.status === 204) return undefined as T;

  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    /* non-JSON error body */
  }

  if (!res.ok) {
    const detail = (body as { detail?: unknown } | null)?.detail;
    if (res.status === 422 && Array.isArray(detail)) {
      throw new ApiError(
        "Please fix the highlighted fields.",
        parseValidation(detail as ValidationItem[])
      );
    }
    throw new ApiError(
      typeof detail === "string" ? detail : `Request failed (${res.status}).`
    );
  }
  return body as T;
}

export const listHotels = () => request<HotelSummary[]>("/api/platform/hotels");

export const getHotel = (id: number) =>
  request<HotelOut>(`/api/platform/hotels/${id}`);

export const createHotel = (payload: HotelIn) =>
  request<HotelOut>("/api/platform/hotels", {
    method: "POST",
    body: JSON.stringify(payload),
  });

export const updateHotel = (id: number, payload: HotelIn) =>
  request<HotelOut>(`/api/platform/hotels/${id}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
