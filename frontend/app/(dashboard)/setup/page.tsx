"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Section } from "@/components/ui/Section";
import {
  ApiError,
  createHotel,
  getHotel,
  listHotels,
  updateHotel,
  type FieldErrors,
} from "@/lib/api";
import { assessEntry } from "@/lib/knowledgeQuality";
import { ADMIN_CHOICE_KEY } from "@/lib/session";
import {
  POLICY_CATEGORIES,
  POLICY_LABELS,
  type HotelIn,
  type HotelOut,
  type PolicyCategory,
} from "@/lib/types";

/**
 * Amenities staff would otherwise retype on every room, spelled the way a
 * guest asks for them. Free text is still available below the presets - the
 * list exists to make the common case one tap, not to constrain anyone.
 *
 * Chosen for Nepali hill and lakeside properties: hot water and backup
 * power are questions guests genuinely ask here, and are the sort of thing
 * nobody thinks to type until someone asks.
 */
const AMENITY_PRESETS = [
  "Air conditioning",
  "Wi-Fi",
  "Hot water",
  "Backup power",
  "Mountain view",
  "Lake view",
  "Private balcony",
  "TV",
  "Mini fridge",
  "Room heater",
  "Attached bathroom",
  "Work desk",
];

/** How often a dirty form is written back. */
const AUTOSAVE_MS = 10_000;

/** Form-local shapes: everything is a string while being typed. */
interface RoomTypeForm {
  /** Stable across renders and reorderings, so a save response can be
   *  matched back to the row that produced it. Not sent to the server. */
  uid: string;
  /** The server's primary key, null until this row has been saved once. */
  id: number | null;
  name: string;
  description: string;
  base_rate: string;
  max_occupancy: string;
  room_count: string;
  amenities: string[];
}

interface PolicyForm {
  uid: string;
  id: number | null;
  category: PolicyCategory;
  content_text: string;
}

let uidCounter = 0;
const nextUid = () => "row-" + ++uidCounter;

const blankRoomType = (): RoomTypeForm => ({
  uid: nextUid(),
  id: null,
  name: "",
  description: "",
  base_rate: "",
  max_occupancy: "2",
  room_count: "",
  amenities: [],
});

const blankPolicy = (): PolicyForm => ({
  uid: nextUid(),
  id: null,
  category: "checkin_checkout",
  content_text: "",
});

/** "Saved just now", then progressively less precise. */
function savedLabel(savedAt: number, now: number): string {
  const seconds = Math.max(0, Math.round((now - savedAt) / 1000));
  if (seconds < 45) return "Saved just now";
  const minutes = Math.round(seconds / 60);
  if (minutes <= 1) return "Saved a minute ago";
  if (minutes < 60) return "Saved " + minutes + " minutes ago";
  return "Saved at " + new Date(savedAt).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
  });
}

export default function SetupPage() {
  const [hotelId, setHotelId] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [errors, setErrors] = useState<FieldErrors>({});

  const [savedAt, setSavedAt] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());

  const [profile, setProfile] = useState({
    name: "",
    description: "",
    city: "",
    address: "",
    phone: "",
    whatsapp_number: "",
    // Front desk hours, whole hours. "Answered outside business hours" in
    // the analytics is measured against these.
    business_hours_start: "9",
    business_hours_end: "18",
    // One site per line in the form; a list in the API.
    embed_domains: "",
  });
  const [roomTypes, setRoomTypes] = useState<RoomTypeForm[]>([blankRoomType()]);
  const [policies, setPolicies] = useState<PolicyForm[]>([blankPolicy()]);

  const [newAmenity, setNewAmenity] = useState<Record<string, string>>({});

  /**
   * The payload as last sent. Autosave compares against this and stays
   * quiet when nothing changed, so an open tab does not rewrite the
   * knowledge base every ten seconds for no reason.
   *
   * Updated on ATTEMPT, not on success: a payload the server rejected must
   * not be retried on a loop until the staff member changes something.
   */
  const lastSent = useRef<string | null>(null);

  // Single property per tenant for the pilot (UI_UX_PLAN: no multi-property
  // switcher), so load the first hotel if one already exists and edit it.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const hotels = await listHotels();
        if (cancelled || hotels.length === 0) return;
        // A platform admin sees every hotel: open the one they last chose
        // on the dashboard. Hotel staff only ever get their own back.
        const remembered = Number(window.localStorage.getItem(ADMIN_CHOICE_KEY));
        const chosen = hotels.find((h) => h.id === remembered) ?? hotels[0];
        const hotel = await getHotel(chosen.id);
        if (cancelled) return;
        setHotelId(hotel.id);
        setProfile({
          name: hotel.name ?? "",
          description: hotel.description ?? "",
          city: hotel.city ?? "",
          address: hotel.address ?? "",
          phone: hotel.phone ?? "",
          whatsapp_number: hotel.whatsapp_number ?? "",
          business_hours_start: String(hotel.business_hours_start ?? 9),
          business_hours_end: String(hotel.business_hours_end ?? 18),
          embed_domains: (hotel.embed_domains ?? []).join("\n"),
        });
        if (hotel.room_types.length) {
          setRoomTypes(
            hotel.room_types.map((rt) => ({
              uid: nextUid(),
              id: rt.id,
              name: rt.name,
              description: rt.description ?? "",
              base_rate: String(rt.base_rate),
              max_occupancy: String(rt.max_occupancy),
              room_count: rt.room_count ? String(rt.room_count) : "",
              amenities: rt.amenities ?? [],
            }))
          );
        }
        if (hotel.policies.length) {
          setPolicies(
            hotel.policies.map((p) => ({
              uid: nextUid(),
              id: p.id,
              category: p.category,
              content_text: p.content_text,
            }))
          );
        }
      } catch (err) {
        if (!cancelled) {
          setFormError(
            err instanceof ApiError
              ? err.message
              : "Could not load existing setup."
          );
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  function updateRoomType(i: number, patch: Partial<RoomTypeForm>) {
    setRoomTypes((prev) =>
      prev.map((rt, idx) => (idx === i ? { ...rt, ...patch } : rt))
    );
  }

  function updatePolicy(i: number, patch: Partial<PolicyForm>) {
    setPolicies((prev) =>
      prev.map((p, idx) => (idx === i ? { ...p, ...patch } : p))
    );
  }

  function toggleAmenity(i: number, amenity: string) {
    setRoomTypes((prev) =>
      prev.map((rt, idx) => {
        if (idx !== i) return rt;
        const on = rt.amenities.includes(amenity);
        return {
          ...rt,
          amenities: on
            ? rt.amenities.filter((a) => a !== amenity)
            : [...rt.amenities, amenity],
        };
      })
    );
  }

  function addAmenity(i: number) {
    const rt = roomTypes[i];
    const value = (newAmenity[rt.uid] ?? "").trim();
    if (!value) return;
    // Case-insensitive, so "wi-fi" typed by hand does not sit beside the
    // "Wi-Fi" chip as a second amenity meaning the same thing.
    const already = rt.amenities.some(
      (a) => a.toLowerCase() === value.toLowerCase()
    );
    if (!already) updateRoomType(i, { amenities: [...rt.amenities, value] });
    setNewAmenity((prev) => ({ ...prev, [rt.uid]: "" }));
  }

  /** Client-side checks, so obvious mistakes never reach the network. */
  const validate = useCallback((): FieldErrors => {
    const e: FieldErrors = {};
    if (!profile.name.trim()) e["name"] = "Resort name is required.";

    roomTypes.forEach((rt, i) => {
      // A row that exists on the server is ALWAYS validated. Without this
      // it could be emptied mid-edit, fail the "touched" test, drop out of
      // the payload and be deleted by the next autosave.
      const touched =
        rt.id !== null ||
        rt.name.trim() ||
        rt.base_rate.trim() ||
        rt.description.trim();
      if (!touched) return; // fully blank new rows are dropped, not flagged
      if (!rt.name.trim()) {
        e["room_types." + i + ".name"] = "Room type name is required.";
      }
      if (!rt.base_rate.trim()) {
        e["room_types." + i + ".base_rate"] = "Rate is required.";
      } else if (!/^\d+(\.\d{1,2})?$/.test(rt.base_rate.trim())) {
        e["room_types." + i + ".base_rate"] =
          "Enter a number, up to 2 decimal places.";
      }
      const occ = Number(rt.max_occupancy);
      if (!Number.isInteger(occ) || occ < 1) {
        e["room_types." + i + ".max_occupancy"] = "Must be at least 1.";
      }
      if (rt.room_count.trim()) {
        const n = Number(rt.room_count);
        if (!Number.isInteger(n) || n < 1) {
          e["room_types." + i + ".room_count"] = "A whole number, at least 1.";
        }
      }
    });

    policies.forEach((p, i) => {
      if (p.id !== null && !p.content_text.trim()) {
        e["policies." + i + ".content_text"] =
          "This policy is saved. Write it out, or remove the row.";
      }
    });

    return e;
  }, [profile, roomTypes, policies]);

  /**
   * The payload, plus the uid behind each submitted row so the response's
   * ids can be matched back afterwards.
   *
   * A row carrying an id is never filtered out, whatever its contents.
   * Absence from this list means "delete it" to the server, and autosave
   * must not reach that conclusion because someone was mid-keystroke.
   */
  const buildPayload = useCallback(() => {
    const rooms = roomTypes.filter(
      (rt) => rt.id !== null || (rt.name.trim() && rt.base_rate.trim())
    );
    const keptPolicies = policies.filter(
      (p) => p.id !== null || p.content_text.trim()
    );
    const payload: HotelIn = {
      name: profile.name.trim(),
      description: profile.description.trim() || null,
      city: profile.city.trim() || null,
      address: profile.address.trim() || null,
      phone: profile.phone.trim() || null,
      whatsapp_number: profile.whatsapp_number.trim() || null,
      business_hours_start: Number(profile.business_hours_start),
      business_hours_end: Number(profile.business_hours_end),
      embed_domains: profile.embed_domains
        .split(/[\n,]/)
        .map((d) => d.trim())
        .filter(Boolean),
      room_types: rooms.map((rt) => ({
        id: rt.id,
        name: rt.name.trim(),
        description: rt.description.trim() || null,
        base_rate: rt.base_rate.trim(),
        max_occupancy: Number(rt.max_occupancy) || 1,
        room_count: rt.room_count.trim() ? Number(rt.room_count) : null,
        amenities: rt.amenities.map((a) => a.trim()).filter(Boolean),
      })),
      policies: keptPolicies.map((p) => ({
        id: p.id,
        category: p.category,
        content_text: p.content_text.trim(),
      })),
    };
    return {
      payload,
      roomUids: rooms.map((rt) => rt.uid),
      policyUids: keptPolicies.map((p) => p.uid),
    };
  }, [profile, roomTypes, policies]);

  /**
   * Write the ids the server assigned back onto the rows that produced
   * them, matched by uid rather than by position - the list may have been
   * edited while the request was in flight.
   *
   * Skipping this would be the churn bug wearing a different hat: a row
   * inserted by one autosave would still look new to the next one, so it
   * would be inserted again and the first copy deleted, ten seconds apart,
   * indefinitely.
   */
  function adoptIds(
    result: HotelOut,
    roomUids: string[],
    policyUids: string[]
  ) {
    setRoomTypes((prev) =>
      prev.map((rt) => {
        if (rt.id !== null) return rt;
        const saved = result.room_types[roomUids.indexOf(rt.uid)];
        return saved ? { ...rt, id: saved.id } : rt;
      })
    );
    setPolicies((prev) =>
      prev.map((p) => {
        if (p.id !== null) return p;
        const saved = result.policies[policyUids.indexOf(p.uid)];
        return saved ? { ...p, id: saved.id } : p;
      })
    );
  }

  /**
   * Autosave. Deliberately narrow about when it will fire:
   *
   *   * never before the property exists - creating one on a timer while
   *     the name is half typed is not a save, it is a surprise
   *   * never while an explicit save is in flight
   *   * never when the form would not validate, and WITHOUT turning the
   *     fields red to say so; a background save may not start shouting at
   *     someone who is still typing
   *   * never when the payload is byte-identical to the last one sent
   */
  const autosave = useCallback(async () => {
    if (!hotelId || saving) return;
    if (Object.keys(validate()).length > 0) return;

    const { payload, roomUids, policyUids } = buildPayload();
    const serialised = JSON.stringify(payload);
    if (serialised === lastSent.current) return;

    lastSent.current = serialised;
    try {
      const result = await updateHotel(hotelId, payload);
      adoptIds(result, roomUids, policyUids);
      setSavedAt(Date.now());
      setFormError(null);
    } catch (err) {
      setFormError(
        err instanceof ApiError
          ? err.message
          : "Could not save automatically. Your changes are still on screen."
      );
    }
  }, [hotelId, saving, validate, buildPayload]);

  // A ref, so the interval below can stay mounted for the life of the page
  // instead of being torn down and recreated on every keystroke - which
  // would reset the ten seconds each time and mean it never fired.
  const autosaveRef = useRef(autosave);
  autosaveRef.current = autosave;

  useEffect(() => {
    const timer = setInterval(() => {
      setNow(Date.now());
      void autosaveRef.current();
    }, AUTOSAVE_MS);
    return () => clearInterval(timer);
  }, []);

  async function handleSubmit(ev: React.FormEvent) {
    ev.preventDefault();
    setSaved(null);
    setFormError(null);

    const clientErrors = validate();
    setErrors(clientErrors);
    if (Object.keys(clientErrors).length > 0) {
      setFormError("Please fix the highlighted fields.");
      return;
    }

    setSaving(true);
    try {
      const { payload, roomUids, policyUids } = buildPayload();
      lastSent.current = JSON.stringify(payload);
      const result = hotelId
        ? await updateHotel(hotelId, payload)
        : await createHotel(payload);
      setHotelId(result.id);
      adoptIds(result, roomUids, policyUids);
      setErrors({});
      setSavedAt(Date.now());
      setSaved(
        "Saved " +
          result.name +
          " with " +
          result.room_types.length +
          " room type(s) and " +
          result.policies.length +
          " policy entries."
      );
    } catch (err) {
      // The payload failed, so forget it was sent - otherwise a corrected
      // form that happens to serialise identically would never retry.
      lastSent.current = null;
      if (err instanceof ApiError) {
        setErrors(err.fieldErrors);
        setFormError(err.message);
      } else {
        setFormError("Something went wrong while saving.");
      }
    } finally {
      setSaving(false);
    }
  }

  if (loading) return <p>Loading setup...</p>;

  return (
    <form onSubmit={handleSubmit} noValidate>
      <div className="dash-head">
        <h1 className="page-title">Resort setup</h1>
        <a className="nav-link" href="/staff">
          ← Dashboard
        </a>
      </div>
      <p className="page-sub">
        {hotelId
          ? "Editing your saved property. Changes save automatically."
          : "Set up your property so the AI receptionist can answer guest questions accurately."}
      </p>

      {formError && (
        <div className="banner banner-error" role="alert">
          {formError}
        </div>
      )}
      {saved && (
        <div className="banner banner-ok" role="status">
          {saved}
        </div>
      )}

      <Section title="Property profile" hint="Basic details guests ask about.">
        <Field label="Resort name" htmlFor="name" required error={errors["name"]}>
          <input
            id="name"
            value={profile.name}
            aria-invalid={!!errors["name"]}
            onChange={(e) => setProfile({ ...profile, name: e.target.value })}
          />
        </Field>

        <Field
          label="Description"
          htmlFor="description"
          hint="A short description of the property. The AI uses this when introducing your resort."
          error={errors["description"]}
        >
          <textarea
            id="description"
            value={profile.description}
            onChange={(e) =>
              setProfile({ ...profile, description: e.target.value })
            }
          />
        </Field>

        <div className="row">
          <Field label="City" htmlFor="city" error={errors["city"]}>
            <input
              id="city"
              value={profile.city}
              onChange={(e) => setProfile({ ...profile, city: e.target.value })}
            />
          </Field>
          <Field label="Phone" htmlFor="phone" error={errors["phone"]}>
            <input
              id="phone"
              value={profile.phone}
              onChange={(e) => setProfile({ ...profile, phone: e.target.value })}
            />
          </Field>
        </div>

        <Field label="Address" htmlFor="address" error={errors["address"]}>
          <input
            id="address"
            value={profile.address}
            onChange={(e) => setProfile({ ...profile, address: e.target.value })}
          />
        </Field>

        <Field
          label="WhatsApp number"
          htmlFor="whatsapp"
          hint="Used later when the WhatsApp channel is connected."
          error={errors["whatsapp_number"]}
        >
          <input
            id="whatsapp"
            value={profile.whatsapp_number}
            onChange={(e) =>
              setProfile({ ...profile, whatsapp_number: e.target.value })
            }
          />
        </Field>

        <Field
          label="Front desk hours"
          htmlFor="hours-start"
          hint="When someone is at reception, in the hotel's time. The dashboard counts enquiries answered outside these hours."
          error={errors["business_hours_end"]}
        >
          <div className="filters">
            <select
              id="hours-start"
              aria-label="Front desk opens"
              value={profile.business_hours_start}
              onChange={(e) => setProfile({ ...profile, business_hours_start: e.target.value })}
            >
              {Array.from({ length: 24 }, (_, h) => (
                <option key={h} value={String(h)}>{String(h).padStart(2, "0")}:00</option>
              ))}
            </select>
            <span>to</span>
            <select
              aria-label="Front desk closes"
              value={profile.business_hours_end}
              onChange={(e) => setProfile({ ...profile, business_hours_end: e.target.value })}
            >
              {Array.from({ length: 24 }, (_, h) => h + 1).map((h) => (
                <option key={h} value={String(h)}>{String(h).padStart(2, "0")}:00</option>
              ))}
            </select>
          </div>
        </Field>

        <Field
          label="Websites that may show your chat"
          htmlFor="embed-domains"
          hint="One per line, e.g. www.yourhotel.com or *.yourhotel.com. Leave empty to allow any website. Other sites will not be able to display your chat."
          error={
            Object.entries(errors).find(([k]) => k.startsWith("embed_domains"))?.[1]
          }
        >
          <textarea
            id="embed-domains"
            value={profile.embed_domains}
            placeholder={"www.yourhotel.com"}
            onChange={(e) =>
              setProfile({ ...profile, embed_domains: e.target.value })
            }
          />
        </Field>
      </Section>

      <Section
        title="Room types and rates"
        hint="Rates are per night in NPR. Add one entry per type of room, not per room."
      >
        {roomTypes.map((rt, i) => (
          <div className="entry" key={rt.uid}>
            <div className="entry-head">
              <span className="entry-label">Room type {i + 1}</span>
              {roomTypes.length > 1 && (
                <Button
                  type="button"
                  variant="link"
                  onClick={() =>
                    setRoomTypes(roomTypes.filter((_, idx) => idx !== i))
                  }
                >
                  Remove
                </Button>
              )}
            </div>

            <div className="row-4">
              <Field
                label="Name"
                htmlFor={"rt-name-" + i}
                required
                error={errors["room_types." + i + ".name"]}
              >
                <input
                  id={"rt-name-" + i}
                  value={rt.name}
                  placeholder="Deluxe Lake View"
                  aria-invalid={!!errors["room_types." + i + ".name"]}
                  onChange={(e) => updateRoomType(i, { name: e.target.value })}
                />
              </Field>

              <Field
                label="Rate per night"
                htmlFor={"rt-rate-" + i}
                required
                error={errors["room_types." + i + ".base_rate"]}
              >
                <div className="rate-prefix">
                  <span>NPR</span>
                  <input
                    id={"rt-rate-" + i}
                    inputMode="decimal"
                    value={rt.base_rate}
                    placeholder="4500.00"
                    aria-invalid={!!errors["room_types." + i + ".base_rate"]}
                    onChange={(e) =>
                      updateRoomType(i, { base_rate: e.target.value })
                    }
                  />
                </div>
              </Field>

              <Field
                label="Max guests"
                htmlFor={"rt-occ-" + i}
                error={errors["room_types." + i + ".max_occupancy"]}
              >
                <input
                  id={"rt-occ-" + i}
                  type="number"
                  min={1}
                  value={rt.max_occupancy}
                  aria-invalid={!!errors["room_types." + i + ".max_occupancy"]}
                  onChange={(e) =>
                    updateRoomType(i, { max_occupancy: e.target.value })
                  }
                />
              </Field>

              {/* Optional. When every room type has one, the assistant can
                  answer "how many rooms do you have?". */}
              <Field
                label="Rooms of this type"
                htmlFor={"rt-count-" + i}
                error={errors["room_types." + i + ".room_count"]}
              >
                <input
                  id={"rt-count-" + i}
                  type="number"
                  min={1}
                  value={rt.room_count}
                  placeholder="optional"
                  aria-invalid={!!errors["room_types." + i + ".room_count"]}
                  onChange={(e) =>
                    updateRoomType(i, { room_count: e.target.value })
                  }
                />
              </Field>
            </div>

            {/* No placeholder here on purpose. The same ghost example in
                every row read as three identical saved descriptions. */}
            <Field
              label="Description"
              htmlFor={"rt-desc-" + i}
              hint="What makes this room different from the others?"
            >
              <input
                id={"rt-desc-" + i}
                value={rt.description}
                onChange={(e) =>
                  updateRoomType(i, { description: e.target.value })
                }
              />
            </Field>

            <Field
              label="Amenities"
              htmlFor={"rt-am-" + i}
              hint="Tap what this room has. Add anything that is missing."
            >
              <div className="chips" role="group" aria-label="Amenities">
                {AMENITY_PRESETS.map((amenity) => {
                  const on = rt.amenities.includes(amenity);
                  return (
                    <button
                      key={amenity}
                      type="button"
                      className={on ? "chip chip-on" : "chip"}
                      aria-pressed={on}
                      onClick={() => toggleAmenity(i, amenity)}
                    >
                      {amenity}
                    </button>
                  );
                })}
                {rt.amenities
                  .filter((a) => !AMENITY_PRESETS.includes(a))
                  .map((amenity) => (
                    <button
                      key={amenity}
                      type="button"
                      className="chip chip-on chip-custom"
                      aria-pressed
                      onClick={() => toggleAmenity(i, amenity)}
                    >
                      {amenity}
                      <span aria-hidden="true"> x</span>
                      <span className="sr-only"> (remove)</span>
                    </button>
                  ))}
              </div>

              <div className="chip-add">
                <input
                  id={"rt-am-" + i}
                  value={newAmenity[rt.uid] ?? ""}
                  placeholder="Something else"
                  onChange={(e) =>
                    setNewAmenity((prev) => ({
                      ...prev,
                      [rt.uid]: e.target.value,
                    }))
                  }
                  onKeyDown={(e) => {
                    // Enter inside a form submits it. Here it means "add
                    // this amenity", which is what someone typing a list
                    // expects it to mean.
                    if (e.key === "Enter") {
                      e.preventDefault();
                      addAmenity(i);
                    }
                  }}
                />
                <Button type="button" onClick={() => addAmenity(i)}>
                  Add
                </Button>
              </div>
            </Field>
          </div>
        ))}

        <Button
          type="button"
          onClick={() => setRoomTypes([...roomTypes, blankRoomType()])}
        >
          + Add room type
        </Button>
      </Section>

      <Section
        title="Policies"
        hint="Guests ask these constantly. Write them the way you would say them."
      >
        {policies.map((p, i) => (
          <div className="entry" key={p.uid}>
            <div className="entry-head">
              <span className="entry-label">Policy {i + 1}</span>
              {policies.length > 1 && (
                <Button
                  type="button"
                  variant="link"
                  onClick={() =>
                    setPolicies(policies.filter((_, idx) => idx !== i))
                  }
                >
                  Remove
                </Button>
              )}
            </div>

            <Field label="Category" htmlFor={"p-cat-" + i}>
              <select
                id={"p-cat-" + i}
                value={p.category}
                onChange={(e) =>
                  updatePolicy(i, {
                    category: e.target.value as PolicyCategory,
                  })
                }
              >
                {POLICY_CATEGORIES.map((c) => (
                  <option key={c} value={c}>
                    {POLICY_LABELS[c]}
                  </option>
                ))}
              </select>
            </Field>

            <Field
              label="Policy"
              htmlFor={"p-text-" + i}
              error={errors["policies." + i + ".content_text"]}
            >
              <textarea
                id={"p-text-" + i}
                value={p.content_text}
                placeholder="Check-in from 2 PM, check-out by 11 AM."
                aria-invalid={!!errors["policies." + i + ".content_text"]}
                onChange={(e) =>
                  updatePolicy(i, { content_text: e.target.value })
                }
              />
              {/* Warn while the field is still on screen. A policy reading
                  "10/12" was accepted once and the assistant went on to
                  state "Check-out is at 12:00 pm" as fact. */}
              {assessEntry(p.content_text, "This policy").map((w) => (
                <p
                  key={w.code}
                  className={"quality quality-" + w.severity}
                  role={w.severity === "high" ? "alert" : undefined}
                >
                  {w.severity === "high" && <strong>Guests may get a wrong answer. </strong>}
                  {w.message}
                </p>
              ))}
            </Field>
          </div>
        ))}

        <Button
          type="button"
          onClick={() => setPolicies([...policies, blankPolicy()])}
        >
          + Add policy
        </Button>
      </Section>

      <div className="actions">
        <Button type="submit" variant="primary" disabled={saving}>
          {saving ? "Saving..." : hotelId ? "Save changes" : "Create property"}
        </Button>
        <span className="save-state" role="status" aria-live="polite">
          {savedAt !== null ? savedLabel(savedAt, now) : ""}
        </span>
        <span className="section-hint">
          Empty room type and policy rows are ignored.
        </span>
      </div>
    </form>
  );
}
