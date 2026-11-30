# MVP Scope
## HospitalityOS — AI Receptionist
Version 1.0 | Stage 1 deliverable

## In Scope (build now)
| Feature | Notes |
|---|---|
| Hotel registration & profile | manual setup, no PMS required |
| Room types & rooms | manual CRUD |
| Hotel policies, amenities, FAQ | manual CRUD, feeds RAG |
| Knowledge base ingestion (RAG, pgvector) | documents + structured fields |
| AI conversation (English) | extractive baseline + optional provider, grounded by RAG |
| AI conversation (Romanized Nepali) | evaluate after the English journey |
| AI conversation (Devanagari Nepali) | evaluate after the English journey |
| Booking-inquiry structured extraction | dates, guest count, room pref |
| Human escalation + staff dashboard | polling is sufficient for pilot scale |
| Website chat widget | embeddable snippet |
| Hotel dashboard (staff) | conversations, KB editor, rooms, inquiries, basic analytics |
| Tenant data isolation | authenticated principal + guest capability |
| AI request logging | prompt/model/tokens/latency/cost |
| Fixed evaluation suite | 30 English cases, then measured language variants |

## Explicitly Out of Scope (MVP)
| Feature | Reason / revisit trigger |
|---|---|
| Live PMS / channel-manager sync | revisit once a paying hotel's actual PMS requirement is known |
| Payment processing (eSewa/Khalti) | knowledge base can *answer* payment questions; processing is v2 |
| Voice AI | out of budget/time for 8-week sprint |
| Native mobile app | dashboard is responsive web only |
| Multi-property enterprise console | single-property-per-tenant is enough for pilot |
| WhatsApp, Facebook Messenger, Instagram DMs | implement a real channel adapter only after the website journey is reliable |
| Full HospitalityOS suite (revenue mgmt, housekeeping, restaurant, accounting, inventory) | post-MVP expansion, see ROADMAP.md |
| Complex tiered billing / metering | flat monthly pricing for pilot |

## Deferred-but-flagged (design so it doesn't block later)
- Keep channel identity separate from conversation state so a future adapter
  does not duplicate the receptionist pipeline.
- Keep an explicit enquiry state; do not model an enquiry as a reservation or
  inventory lock.
