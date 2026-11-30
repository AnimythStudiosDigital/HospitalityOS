# HospitalityOS roadmap

Status: checkpoint plan, 17 November 2026

The first release is a website receptionist, not the full HospitalityOS
suite. The next milestone is security and one complete guest journey, not
another channel or a larger dashboard.

## Release sequence

| Milestone | Outcome | Gate |
|---|---|---|
| R0 | Canonical structure and scope | No duplicate source-of-truth plans |
| R1 | Staff setup and knowledge routes secured | Unauthenticated writes fail; tenant scope comes from JWT |
| R2 | Guest conversation capability added | Numeric transcript IDs alone disclose nothing |
| R3 | Complete journey verified | Policy edit → sourced answer → corrected enquiry → handoff |
| R4 | Two-property isolation suite | No cross-tenant disclosure in database-backed tests |
| R5 | Fixed 30-case English evaluation | No invented booking confirmation; unsupported cases reviewed |
| R6 | Pilot hardening | Clean Compose start, migrations, readiness, backups, and runbook |
| R7 | One pilot property live | Staff can operate without developer intervention |

R1–R5 are the release gate. R6–R7 are deployment and pilot readiness.

Progress at 30 November 2026: R0, R1, R2 and R4 are done (PR #1). R3 and
R5 are next; R6 starts with the first deploy. Item-level status lives in
`../product/PROJECT_MANAGEMENT.txt`.

## Evaluation

Start with 30 English scenarios:

* 10 answerable factual questions
* 5 unsupported questions
* 5 contextual follow-ups
* 5 booking and correction cases
* 5 handoff or adversarial cases

Keep a held-out set. Report pass/fail, source relevance, false-confidence
answers, fallback frequency, latency, and provider cost. Add Romanized Nepali
and Devanagari variants after the English journey is stable.

## After the pilot

Prioritize only from observed pilot demand:

1. One model-router Ollama adapter and a controlled comparison.
2. A real channel adapter, starting with WhatsApp only if the pilot requires it.
3. Availability or PMS integration only when a paying property requires it.
4. Additional channels and hospitality operations modules after the
   receptionist has repeatable adoption.

Revenue management, POS, housekeeping, accounting, payments, voice, billing,
and multi-industry expansion are not current engineering milestones.
