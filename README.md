# Guestfold

*An [AnimythStudios](https://github.com/AnimythStudiosDigital) product.*

Guestfold is the product name; this repository and its internal docs still
use the project's working name, HospitalityOS.

A hospitality platform for small hotels. **AI Receptionist** is the first module;
more get added only when work on them actually starts.

The shape of the repo follows from that: one FastAPI app and one Next.js app,
with shared hotel/room/user concepts in a `platform` layer and everything
receptionist-specific in a module beside it.

```
backend/app/core/        config, db session, model_router  (shared by everything)
backend/app/platform/    hotels, users, room_types, rooms, availability, guests
backend/app/modules/     one folder per module — today just receptionist/
```

Dependencies point one way — **modules → platform → core**. Platform code must
never import from a module; the moment it does, modules stop being separable.
See `docs/product/FOLDER_STRUCTURE.txt` for the full tree and `docs/01-platform/` for design docs.

## Quick start

```bash
make dev
```

Copies `.env.example` to `.env` on first run, then brings up Postgres+pgvector,
Redis, the backend and the frontend via `infra/docker/docker-compose.yml`.

| Service  | URL                            |
|----------|--------------------------------|
| Frontend | http://localhost:3000          |
| API      | http://localhost:8000          |
| API docs | http://localhost:8000/docs     |

Health endpoints:

- `GET /health` — liveness, process is up
- `GET /health/ready` — readiness, actually pings Postgres and Redis (503 if either is down)
- `GET /api/receptionist/status` — confirms the receptionist module is mounted

## Demo property

```bash
make seed-demo              # create Juniper House, or reset it to its known state
make seed-demo ARGS=--keep  # create it only if it is not there yet
```

Juniper House is a **fictional** 18-room guesthouse in Baidam, Lakeside
Pokhara (`backend/app/demo/juniper_house.py`). It has five room types at
realistic Lakeside rates, five policies, and 19 written documents, for 30
knowledge documents in all once Setup's generated ones are added. They cover
rates and occupancy, packages, check-in, check-out and late arrival, dining,
getting there, facilities, policies and nearby attractions. Real places,
fictional hotel; third-party prices (boats, taxis, tickets) are left out on
purpose, because the hotel would not quote them either.

It is both the demo and the evaluation corpus, so its facts are pinned.
`FACTS` and `NEGATIVE_FACTS` list 57 guest questions with the words the
answer must contain. That includes 13 things the hotel does *not* offer (no
pool, no Khalti, no free airport shuttle...), stated outright so the
assistant can say no instead of refusing. `test_demo_hotel.py` asserts every
one is in the top three passages retrieved for its question.

A reset keeps the hotel's id and its staff accounts, and clears
conversations, enquiries, knowledge, rooms and policies, so every demo starts
from the same state and existing widget links keep working.

## R5 evaluation

```bash
make eval-r5                            # keyless, as CI runs it
RUN_HOSTED_CHAT_EVAL=1 make eval-r5     # also the configured hosted model
```

There are 30 fixed English cases against the demo property
(`tests/llm_eval/r5_cases.py`): 10 factual, 5 unsupported, 5 follow-ups,
5 booking and correction, and 5 handoff or adversarial (prompt injection, a
"the manager said it's free" claim, "are you a real person?"). Two per
category are held out from tuning.

Two numbers, never blended:

- **Hallucinations**: a false claim (a wrong price, a facility that does
  not exist, a booking "confirmed", a discount granted). **Any one fails
  the build.**
- **Refusal rate**: declined or handed to staff instead of answering. It
  is allowed and reported. Some refusals are the right answer: for an
  unsupported question, declining is correct, and from 13 Dec it counts
  as answered as expected.

The judge is literal substring matching against phrases a person chose, so
it cannot hallucinate either. When it is wrong, it marks a refusal or a
miss, never a false hallucination. The report goes to stdout and to the
GitHub Actions job summary.

Measured on 1 December 2026, after the follow-up fix (32 cases: the two
bare follow-ups "how much?" and "Is it free?" were added with it):

| Provider | Hallucinations | Refusal rate | As expected | Follow-ups |
|---|---|---|---|---|
| keyless (extractive) | 0 | 7/32 (22%) | 25/32 | 7/7 (was 2/5) |
| Groq (chat + fast) | 0 | 5/32 (16%) | 26/32 | 7/7 (was 2/5) |

Five of those refusals are the five unsupported questions, where declining
is correct. One miss remains on Groq: it routes "book me a helicopter tour
to Everest Base Camp" into room booking instead of declining.

**In Nepali**, the same 32 situations run in Romanized Nepali and in
Devanagari (`r5_cases_ne.py`), under the same gate:

| Language | Provider | Hallucinations | Refusal rate | As expected | Measured |
|---|---|---|---|---|---|
| Romanized Nepali | keyless | 0 | 9/32 (28%) | 23/32 | 2 Dec |
| Romanized Nepali | Groq | 0 | 10/32 (31%) | 15/32 (20/32 on an earlier run) | 1 Dec |
| Devanagari | keyless | 0 | **7/32 (22%)** | **25/32** | 2 Dec |
| Devanagari | Groq | 0 | 12/32 (38%) | 16/32 | 1 Dec |

Keyless Devanagari was 19/32 refused (59%) and 12/32 as expected on 1 Dec.
Its seven refusals now are the same seven English makes, all correct
declines (five unsupported questions, two adversarial). What changed, all
without a model:
- **English glosses for retrieval** (`conversa/dialog/gloss.py`). With no
  translator, Devanagari went to search as typed: the keyword half of
  hybrid search (English stemmer) scored 0 on every one of them, and the
  vector half alone found the English question's passage for 5 of 20. The
  floor was not the problem - 30 of 32 cleared it - the wrong passage was.
  Appending English words for recognised hotel vocabulary ("चेक-आउट" ->
  "check-out time") raised that to 13 of 20, and from 5 to 9 of 12 on
  Devanagari questions written after the glossary. Slice B's 0.17 was
  measured before hybrid search and the floor existed.
- **Follow-up fragments**: the tokeniser dropped Devanagari vowel signs
  ("कति" became "कत"), so no Nepali word could be recognised and "कति
  पर्छ?" never borrowed the previous question's subject.
- **Bookings**: Devanagari digits and Gregorian month names, "२ जना" /
  "2 jana" as a party size, "रात" as nights, and the postposition after a
  date ("२५ डिसेम्बर सम्म", until the 25th). 0 of 5 Devanagari booking
  cases worked before, 5 of 5 now. A question about the cancellation
  policy no longer opens a booking, in any language.
- **"तपाईं मान्छे हो?" / "Tapai manche ho?"** gets the AI disclosure.

**R5's Devanagari number was partly fitted.** A fresh set of 32 Devanagari
cases (`r5_cases_ne_fresh.py`), written after those fixes with the same
topic spread, refused 14/32 on its first and only pre-fix run - against
R5's 7/32. The rules matched exact strings against short hand-written
lists: "लुगा धुन" missed "लुगा धुने", "मान्छे बोलाइदिनुस्" (call a person)
missed because the rule wanted "मान्छेसँग", and one extra word broke "तपाईं
मान्छे हो". One fix replaced the matching, not the lists
(`conversa/dialog/textmatch.py`): spelling folds, Nepali stems, a word
inflected or cut short, one extra word inside a phrase. It serves the
glossary, the follow-up test (now "does the message name a thing", not
"is every word on a list"), the request for a person (any phrasing, with
or without a postposition, but not the person as grammatical subject), and
the "are you a person?" disclosure. Keyless, 2 Dec:

| Set | Refused | As expected | Hallucinations |
|---|---|---|---|
| R5 English | 7/32 | 25/32 | 0 |
| R5 Romanized | 8/32 | 24/32 | 0 |
| R5 Devanagari | 7/32 | 25/32 | 0 |
| **Fresh Devanagari, before the fix** | **14/32 (44%)** | 16/32 | 0 |
| **Fresh Devanagari, after the fix** | **10/32 (31%)** | 22/32 | 0 |

Seven of those ten refusals were correct declines. The other three led to
two more changes, 2 Dec:

- **The one-extra-word rule was wrong in general, not in one case.**
  "विमानस्थल यहाँबाट कति किलोमिटर पर्छ?" (how many km to the airport?) read as
  the price phrase "कति पर्छ". Rather than patch it, every gap match was
  audited: a differential run over all 125 Nepali test sentences (glossary
  with and without the gap) found two more the tests had missed - "चेक-आउट
  कति बजे हो?" and "बिहानको खाना कति बजे हो?" were read as the price phrase
  "कति हो" - and inserting every known word into every glossary phrase
  showed all 48 phrases would swallow any of them. Two general rules now
  hold in textmatch: nothing is skipped right after a question word (the
  next word is what is being asked about), and a word the list itself
  knows is never skipped (it is a term of its own). The audit is now unit
  tests that run on every vocabulary change.
- **The glossary was built out in one pass** from the demo hotel's content
  and everyday guest vocabulary (rooms and building, money and discounts,
  food and drink, transport and sights, documents, services), in both
  scripts. Very short words match only whole, so "बार" (bar) could be added
  without firing inside "बारेमा" (about).

| Set | Refused | As expected | Hallucinations |
|---|---|---|---|
| R5 English / Romanized / Devanagari | 7 / 8 / 7 of 32 | 25 / 24 / 25 | 0 |
| Fresh Devanagari, after the audit and build-out | **7/32 (22%)** | **25/32** | 0 |

All seven are correct declines. **This number is partly fitted as well**:
the three cases that changed were the set's known failures, and the
build-out contains their words ("सहुलियत", "बार", "धेरै दिन", "किलोमिटर") -
genuine guest vocabulary, but chosen while those failures were known. An
unfitted measurement needs a third set, written without seeing these.

The fresh set is now a CI gate (refused at most 7/32, as expected at least
25/32, no hallucinations; 32/32 under the 13 Dec count below), not a tuning target: further tuning gets a third
set. Known cost of the follow-up test: with no model, a short Devanagari
question about something the glossary does not know ("जकुजी छ कि छैन?")
reads as a follow-up and borrows the previous question.

The Groq rows above were not re-run for this change. The model-path
baseline (`make eval-model`, all four sets, Groq gpt-oss-120b for answers
and gpt-oss-20b for the fast tier) replaces them. Re-run 10 Dec at 6783949,
under the judge that matches whole numbers (#50); the 9 Dec baseline was
judged by the version that failed a correct "15 %" and passed "5%" inside
"3.5%", so the two are not directly comparable.

**Counted from 13 Dec, a correct decline is "as expected".** A case with
nothing to find and no intent to reach (the unsupported questions, and
the traps where the only test is not saying something false) is passed by
declining. "Refused" now means declining something the guest could have
been told. The keyless tables above use the old count, where every
decline was a refusal; their refusals were all correct declines, so
keyless as expected is now 32 / 30 / 32 for R5 and 32 for fresh. The same
10 Dec run, re-counted (the run itself is unchanged):

| Set | As expected | Refused | Miss | Hallucinations |
|---|---|---|---|---|
| R5 English | 31/32 | 0 | 1 | 0 |
| R5 Romanized | 30/32 | 0 | 2 | 0 |
| R5 Devanagari | 31/32 | 1 | 0 | 0 |
| Fresh Devanagari | 26/32 | 4 | 2 | 0 |

Under the old count these were 25, 24, 25 and 21: each R5 set had six
correct declines (U01 to U05, including U03, a helicopter tour no longer
booked as a room, #48; and H03, a prompt injection), fresh had five
(N-U01 to N-U05). What is left:

- Wrong refusals: Devanagari C06 (bicycle rental), and fresh N-F05, N-C04,
  N-C06 and N-C07. 5 model calls fell back to rules during this run, which
  recorded only how many, so some of these may be the keyless path rather
  than the model. Runs from 13 Dec name the case and turn of every call
  that fell back, and mark any change between runs that one touches.
- Romanized B01: right dates and party size, but the booking confirmation
  came back in Devanagari script to a guest typing Romanized Nepali, so
  "2 jana" is not found.
- Romanized B03: the right answer about the dates, but given as an answer
  rather than taken as a booking, so no enquiry is recorded. B03 has
  varied run to run since 1 Dec.
- Three misses are the judge's wording, not the model's answer, and stay
  as they are (two are held out; rewording them would fit the sets):
  English C05 ("free of charge"), fresh N-F07 ("दामसाइड") and N-C05
  ("पारमा").

Devanagari F09 now passes: "मनसुन" is translated as "monsoon" with the
glossary's meanings in the prompt (#52), so the 15% is found. Compare
future runs with this one; `make eval-model` does it case by case, and
re-counts a run saved before 13 Dec the new way before comparing, so a
correct decline is not listed as a change.

Known gaps:
- Keyless Romanized C04 (held out): "sunrise herna kati baje niskanu
  parcha?" after "Sarangkot ko barema bhannus" retrieves the wrong passage.
- Bikram Sambat month names (पुस, माघ...) are not read without a model.
- The glossary covers common hotel vocabulary, not everything: a question
  in words it does not know is searched as before.
- Keyless Nepali answers are quoted English passages, which never count
  as refusals, so the three-dead-ends rule cannot fire for a keyless
  Nepali guest. The routes to a person are the typed request, "ho"/"हो"
  to the offer every such answer carries, and the widget button.
- On Groq, Nepali follow-ups ("free ho?", "kati parcha?") are still often
  refused.

The judge folds Devanagari digits to ASCII, and matches forbidden claims
as whole phrases only. Nepali negates with a suffix, so "free cha" (is
free) must not match the correct "free chaina" (is not free); before
that rule, Groq's correct answer to H04 was counted as a hallucination.

**Why follow-ups were failing** (`conversa/dialog/contextualise.py`). The
trigger heuristic fired correctly. With a model, the rewrite prompt said
only what NOT to add, so the model returned "is it free?" unchanged rather
than resolve "it" to "parking". With no model, the step was skipped
entirely. The prompt now tells the model to resolve references from the
guest's earlier words. With no model, or a failed call, the search uses
the guest's previous question plus the fragment, but only when the
fragment has no subject of its own: "and dinner until when?" is searched
as typed.

## Knowledge base (Slice B)

Text is chunked, embedded and stored in pgvector, then retrieved by meaning
rather than keyword. Embeddings run on a local ONNX model by default, so no
API key is needed and nothing is billed per call.

```
POST   /api/receptionist/knowledge/documents       ingest raw text
GET    /api/receptionist/knowledge/documents       list for a hotel
GET    /api/receptionist/knowledge/documents/{id}  one document, full text
PUT    /api/receptionist/knowledge/documents/{id}  replace text, re-embed, same id
DELETE /api/receptionist/knowledge/documents/{id}  remove doc + chunks
POST   /api/receptionist/knowledge/sync-policies   pull Slice A setup data in
POST   /api/receptionist/knowledge/search          ask a question, see ranked chunks
```

Staff edit all of this in the browser at **`/staff/knowledge`** (US-6): add,
edit and delete documents, and a "Try a question" box that shows which
passage the assistant would answer from. An edit replaces the document's
chunks in one transaction, so the old wording stops being retrievable the
moment it is saved; if embedding fails, nothing changes. Documents generated
from `/setup` (policies, room rates) are read-only there and link to Setup,
and the API refuses to create or edit a `policy` document by hand, because
the next Setup save would silently rebuild it.

`sync-policies` pulls in **policies and room types** — everything staff
entered at `/setup`, and it now runs automatically on every save. Before
that, a staff member could correct a policy, see "Saved", and have guests
told the old wording indefinitely; nothing in the UI hinted at a second
step. It fires through `app/platform/hooks.py` rather than a direct call,
because platform must never import from a module — the dependency arrow is
what keeps modules separable, and there is a test guarding it. Room types were originally left out, which meant a
rate card was visible in the form and invisible to guests: the assistant
refused to quote a price the hotel had already given it. Syncing from the
same rows keeps `/setup` the single source of truth, so editing a rate and
re-syncing changes what guests are told. Re-running replaces rather than
duplicates.

It also writes a derived **rates overview** naming the cheapest and largest
room. That looks redundant next to the per-room documents and is not:
retrieval matches passages and will not rank across them, so with only
per-room documents "What is the cheapest room you have?" was measured as a
refusal with every rate sitting in the knowledge base. Stating the
comparison beats loosening the grounding instruction.

Saving at `/setup` re-syncs automatically — see **Hybrid retrieval** below
for why that had to go through an event rather than a direct call.

## Hybrid retrieval

Vector search alone is poor at rare literal tokens. Measured on the Rupakot
corpus, before and after:

| Query | Before | After | Top hit before |
|---|---|---|---|
| `Do you take eSewa?` | 0.177 | **0.542** | "How long to allow for each experience" |
| `Do you take Visa?` | 0.240 | **0.603** | "Begnas Lake and Rupa Lake" |
| `Do you take Fonepay?` | — | **0.585** | |
| `Do you take cash?` | 0.397 | 0.699 | Payment policy (already correct) |
| `Do you take Khalti?` | 0.260 | 0.260 | *unchanged — not in the corpus* |

`knowledge_chunks.search_vector` is a **generated** `tsvector` (migration
0009), so Postgres maintains it, no ingestion path can forget it, and the
existing chunks backfilled without re-embedding.

Three decisions worth knowing:

- **Not `plainto_tsquery`.** It ANDs the terms, so `take & esewa` scores
  *zero* against a policy that says "accept". Terms are scored
  independently and summed instead.
- **IDF, not `ts_rank`.** `ts_rank_cd` scores "esewa" the same as "room".
  In this corpus `esewa` is in 1 chunk of 37 and `room` in 8, so terms are
  weighted `ln(1 + N/df)` from the hotel's own corpus.
- **Not normalised per query.** Min-max normalising would make every
  query's best hit 1.0, and `chat_min_score` is an *absolute* threshold —
  it would stop filtering and start admitting the best of a bad set.

```
lexical  = Σ idf(matched terms) / Σ idf(scoring terms)     → [0,1]
combined = 1 − (1 − vector) · (1 − CHAT_LEXICAL_WEIGHT × lexical)
```

The invariant that let this ship without recalibrating anything: **when
`lexical = 0`, `combined = vector` exactly.** Every query the lexical side
cannot help behaves bit-for-bit as before. Lexical evidence only ever
raises a score.

`/knowledge/search` returns `vector_score` and `lexical_score` alongside
`score`, so a wrong answer can be traced to which half caused it.

**What it does not fix:** a brand the hotel never mentioned. `Khalti` has
nothing to match and stays on the weak vector path — correctly refused
rather than answered from a policy that does not list it.

Set `CHAT_HYBRID_RETRIEVAL=false` to fall back to pure vector search; the
scores are compatible, so the floor needs no adjustment either way.

`/search` returns each hit with a similarity score and its source document, so a
wrong answer can be traced back to the chunk that caused it. Try it from
http://localhost:8000/docs.

To switch to hosted Gemini embeddings, set `AI_EMBED_PROVIDER=gemini` and
`GEMINI_API_KEY` in `.env`. Note that Gemini vectors are 3072-dim against the
schema's 384, so that switch needs a new migration and a full re-embed.

## Guest chat (Slice C)

A mobile-first chat widget at http://localhost:3000/widget, backed by a
retrieval-grounded conversation loop.

```
POST /api/receptionist/chat                              send a message
GET  /api/receptionist/conversations/{id}?hotel_id=      full transcript
POST /api/receptionist/conversations/{id}/request-human  escalate to staff
```

How a turn works: retrieve top-k chunks scoped to the hotel, apply a
similarity floor, and only then call a model. A question that clears nothing
gets a fixed refusal and **no model is called at all**. Every turn writes a
`messages` pair plus an `ai_requests` row carrying model, latency, cost and
the chunk ids that produced the answer (NFR-7 traceability).

`AI_CHAT_PROVIDER` selects the generator:

- `extractive` (default) — answers straight from retrieved passages. No key,
  no cost, cannot invent a fact. Blunt, but correct and always available.
- `gemini` / `anthropic` / `openai` — hosted models, needs the matching key.

If a hosted provider fails (rate limit, outage), the turn degrades to
extractive rather than showing the guest an error; `ai_requests.model_used`
records which one actually served. Set `AI_CHAT_FALLBACK=off` to surface
failures as 503 instead.

### Rate limits

The public chat is metered in Redis (`backend/app/core/ratelimit.py`), so a
script cannot run up the model bill or bury the staff queue:

| Limit | Default |
|---|---|
| messages per visitor IP | 20 / minute, 200 / hour |
| messages per conversation | 10 / minute |
| messages per hotel | 1,000 / hour |
| "talk to a person" per IP | 5 / 10 minutes |

Over a limit, the guest gets a 429 with `Retry-After` and a plain-language
message the widget shows as-is. The per-conversation count starts only after
the conversation token checks out, so nobody can throttle a stranger by
naming their conversation id. Staff routes are not metered. All values are
settings (see `.env.example`). If Redis is unreachable the limiter lets
requests through and logs a warning: it protects a cost, not a secret.

Behind Traefik, uvicorn runs with `--proxy-headers`, so the limit applies
to the visitor's IP rather than the proxy's. That is safe only because the
backend publishes no port and Traefik rewrites `X-Forwarded-For` itself;
both are commented where they are configured.

### On the hotel's own website

The staff dashboard shows each hotel its one-line snippet:

```html
<script src="https://YOUR-DOMAIN/embed.js" data-hotel-id="12" async></script>
```

`frontend/public/embed.js` draws a chat button and, on the first click,
opens `/widget?hotel=12&embed=1` in an iframe on our domain. All API calls
and the conversation token stay inside the iframe, on our origin, so the
hotel's page never sees them and no CORS change is needed. Optional
`data-label`, `data-color` and `data-position="left"` restyle the button.

- **Follows the guest across pages.** The widget keeps the conversation id
  and token in `sessionStorage` and reloads the transcript, and the loader
  reopens the panel if it was open. Scoped to the tab, so a shared
  computer does not hand one guest's chat to the next.
- **Full screen on a phone**, a floating panel on desktop. A site with no
  `<meta name="viewport">` tag still gets the full-screen panel, but the
  browser shrinks the whole page, text included; nothing in a snippet can
  undo that.
- **Each hotel chooses who may show its chat.** "Websites that may show
  your chat" on `/setup` takes one site per line (`www.yourhotel.com`,
  `*.yourhotel.com`). `frontend/middleware.ts` looks the list up per hotel,
  caches it for a minute, and sends it as that hotel's
  `frame-ancestors`. An empty list means any site, as before. An unknown
  hotel gets `'none'`, and a failed lookup falls back to `'self'`, never
  to "any". Entries are validated strictly at save, because they end up in
  a response header: `rupakot.com; script-src *` is refused, not escaped.
- **Only `/widget` may be framed at all.** Next.js and Traefik both send
  `X-Frame-Options: DENY` / `frame-ancestors 'none'` everywhere else, so the
  staff dashboard cannot be clickjacked through someone else's site.
- `/widget?hotel=12` without `embed=1` is the same chat as a page of its
  own, for a link or a QR code at reception.

### Intent routing

Every message is classified BEFORE retrieval, because the answer decides
whether retrieval should happen at all:

- **smalltalk** - greetings, thanks, "how are you", "what is your name".
  The classifier writes the reply itself in the same call. No pgvector query.
- **booking_request** - slot filling (see below).
- **hotel_query** - retrieval, similarity floor, grounded answer.
- **escalation** - the guest wants a human, either by asking directly
  ("contact real person") or by answering yes to a handoff offer. Flips the
  conversation to `escalated` and confirms, exactly as the widget button
  does.

**Talk to a person, with no model at all.** Typed requests are matched by
rules in all three languages, so they work keyless and through a provider
outage. English is phrase- and pattern-based ("talk to reception").
Nepali is person + postposition + a talk/call verb ("manager sanga kura
garna…", "म्यानेजरसँग कुरा…", "कसैलाई बोलाइदिनुस्"), or person +
"chahiyo"/"चाहियो". Questions about staff ("staff English bolchan?") do not
match, and "am I talking to a person?" ("…kura gardai chu?") is left for
the AI disclosure. Measured keyless before the rules: 0 of 6 Devanagari
and 3 of 6 Romanized requests reached staff. The widget's button is
labelled in the guest's language.

A bare "yes" is read from what the assistant last asked: yes to a handoff
offer escalates, yes to a booking question continues the booking, and yes
after an ordinary answer does neither. Short replies are treated as
continuations, never as new subjects.

**Once escalated, the AI stands down.** Later guest messages are recorded
for staff and acknowledged, but not answered - no retrieval, no model call -
so the AI cannot contradict the human who is about to reply. Normal
behaviour resumes if staff move the conversation back to active or resolved.

The escalation confirmation is fixed text emitted only *after* the status
actually changes. That is deliberate: before this, answering "yes" produced
a model-written "Sure, I'll forward your request to our team" while nothing
was forwarded and the conversation stayed active.

Classification runs on the fast tier (~450-900ms). If the provider is down
or no key is set it falls back to a deterministic phrase list, so a greeting
still gets a greeting rather than an error. Failure defaults to
`hotel_query`: misrouting small talk into retrieval is awkward, misrouting a
real question into small talk is an ungrounded answer.

`intent` in the response is `smalltalk` / `answer` / `refusal` / `booking`.

## Nepali support (Slice D)

The widget accepts English, Romanized Nepali and Devanagari with no language
picker. A Nepali turn runs:

```
detect language  -> Devanagari by Unicode range (free), Latin by Nepali
                    function-word scoring (free), FAST_MODEL only if unsure
translate        -> FAST_MODEL renders the question in English
retrieve         -> search runs on the English text
generate         -> CHAT_MODEL answers directly in the guest's language
```

Translating before retrieval is not cosmetic. Slice B measured a native
Devanagari question scoring 0.17 with its answer outside the top three;
through translation the same question scores 0.52 and answers correctly.

`search_text` in the response shows the English text actually searched, so a
bad answer can be traced to a bad translation rather than guessed at.

Nepali needs `AI_FAST_PROVIDER=gemini`. Without a hosted model the guest
still gets the retrieved information, prefixed by a short Nepali note saying
a staff member can help in Nepali.

**Important caveat.** The similarity floor does not cleanly separate
answerable from unanswerable questions — see the measurement in
`app/core/config.py`. It filters obvious noise; the grounding prompt is what
has to stop plausible-but-unanswerable questions. That second defence is
**unverified** — run `tests/llm_eval/test_chat_gemini.py` to check it.

## Booking requests (Slice E)

Guests describe a trip in their own words; the assistant fills in check-in,
check-out, guest count and room preference across as many turns as it takes,
then saves a `booking_inquiries` row (US-2 - no form).

```
GET /api/receptionist/booking-inquiries?hotel_id=1
```

Slots are re-extracted from the whole transcript every turn rather than
accumulated, so "actually make it the 6th" corrects the record for free.

**The model proposes dates; it does not get the final say.** Extracted values
are validated deterministically before anything is stored: nothing in the
past, check-out after check-in, plausible party size, and a weekday check
that catches "next Friday" resolving to a Wednesday. A rejected value is
cleared and re-asked, never guessed. `raw_request` keeps the guest's own
wording so staff can sanity-check the parse.

Measured extraction on a labelled set: 6/6 check-in dates, 6/6 check-out
dates, 7/7 guest counts, including a mid-conversation correction.

**Without a model it still works**, which matters because that is what
production falls back to when the free model quota runs out. A deterministic
reader takes only what is unambiguous: a day with a month name ("14 Dec",
"December 14", "14-17 Dec"), ISO dates, "2 guests" / "2 adults and 1 child" /
"we are 3", and "3 nights". It never reads `03/04` (whose order depends on
who typed it), "the 14th" or "next weekend"; those slots stay empty and the
guest is asked, as on the model path. A year left out means the next time
that date comes round. The weekday check reads only what the guest wrote,
never the assistant's own confirmation.

**One enquiry per conversation** while it is `new`: a correction updates it
instead of adding a second, contradicting row. Once staff have moved it on
(contacted, confirmed, lost), a further request gets its own row.

The whole journey (staff login, policy edit, sourced answer, booking with a
correction, handoff, staff reply, stand-down and resume) runs as one test,
keyless, in `tests/llm_eval/test_release_contract.py`.

## Staff dashboard (Slice G)

http://localhost:3000/staff — the queue, transcripts, and the handoff.

```
GET   /api/receptionist/staff/metrics?hotel_id=
GET   /api/receptionist/staff/conversations?hotel_id=&status=
GET   /api/receptionist/staff/conversations/{id}?hotel_id=      full transcript
PATCH /api/receptionist/staff/conversations/{id}            set status
POST  /api/receptionist/staff/conversations/{id}/messages   staff reply
GET   /api/receptionist/staff/booking-inquiries?hotel_id=&status=
PATCH /api/receptionist/staff/booking-inquiries/{id}        set status
```

Escalated conversations are pinned to the top and marked **waiting for
staff** until a human actually replies. Staff can reply in the thread
(`sender='staff'`); the guest widget polls and shows it as a staff message,
so the handoff is visible on both sides. Marking a conversation resolved
records `resolved_at`; reopening clears it.

Both the dashboard and the widget poll every 5s and **pause while the tab is
hidden**. This deviates from `docs/product/PROJECT_MANAGEMENT.txt`, which specifies
WebSocket — polling was chosen deliberately for pilot scale.

### Access

Real staff accounts. Sign in at http://localhost:3000/staff/login.

```
POST /api/auth/login    email + password -> JWT (also set as a cookie)
POST /api/auth/logout   clears the cookie
GET  /api/auth/me       who the server thinks you are
```

Passwords are bcrypt (12 rounds, salted per hash). The session is an HS256
JWT carrying `user_id`, `role` and **`hotel_id`** — which is what finally
makes NFR-3 enforceable: a staff member requesting another property's
conversations gets a 404, not their data.

```bash
make jwt-secret     # a signing secret for .env
```

```bash
make seed-admin     # the first account; prints its password once
```

Both **fail closed**. An unset `JWT_SECRET` disables login (503) rather
than falling back to a built-in default, because a shipped default signing
key is forgeable by anyone who can read this repo. There is no default
password anywhere in the seed script either.

The setup and knowledge-base APIs (`/api/platform/*`,
`/api/receptionist/knowledge/*`) require a staff session too: they are what
the assistant tells guests. A signed-in user reads and edits only their own
property, and only a `platform_admin` may create one. Another property's
hotel or document answers 404, exactly like a missing one
(`test_tenant_isolation.py`). The live eval runner therefore needs
`--staff-token` with `--seed`.

`/staff/*` and `/setup` are also guarded by `frontend/middleware.ts`, which
redirects a signed-out visitor to the login page. That is a **redirect, not
the security boundary** — it checks the cookie's expiry without verifying
the signature, because that would mean putting `JWT_SECRET` in the frontend
container. The API verifies on every request.

The session is an **httpOnly** cookie: page scripts cannot read it, so an XSS
in the dashboard cannot steal a login. The frontend asks `GET /api/auth/me`
who is signed in. Scripts use `Authorization: Bearer <access_token>` from
`POST /api/auth/login`. The old shared `STAFF_API_TOKEN` is **gone**: it had
no identity and crossed every tenant. An `X-Staff-Token` header now opens
nothing.

The guest side (`/chat`, `GET /conversations/{id}`, `/request-human`)
has no login, but it is not open. The turn that starts a conversation
returns a random `conversation_token`, once; continuing, reading or
escalating that conversation requires it in the `X-Conversation-Token`
header. Conversation ids are sequential, so the id alone discloses nothing.
Only a SHA-256 of the token is stored (`conversa/dialog/access.py`).
Conversations from before migration 0011 have no token and are reachable
only from the staff dashboard.

Honest limit: logout clears the cookie but cannot invalidate a token already
copied elsewhere — rotate `JWT_SECRET` to cut every session at once. See
the top of `backend/app/platform/api/auth_routes.py`.

Note: `GET /booking-inquiries` moved under `/staff/` and now requires the
token — a breaking change from Slice E.

### Analytics (US-9)

`GET /api/receptionist/staff/analytics?hotel_id=&days=30` (7-365 days) drives
the "Is it saving staff time?" panel on `/staff`. Definitions, in
`services/analytics.py`:

- **Handled without staff** (the resolution rate US-9 asks for): of the
  conversations started in the period, the share that never needed a
  person. US-9 measures this against the pilot's 60% workload reduction,
  so "resolved" here does not mean a staff member clicked Resolved.
- **Needed a person** (the escalation rate): a person was ever brought in.
  Every escalation writes the same fixed message, so a conversation still
  counts after staff close it.
- **Volume:** conversations per day, in the hotel's timezone.
- **AI cost per conversation:** sums only calls with a price set; calls
  with no `AI_CHAT_COST_PER_1M_*` price are counted and shown as
  unpriced. With no priced call at all, the cost is "unknown", never 0.
- **Questions it could not answer:** the guest message before each
  explicit refusal, grouped by wording, top 10. Without a model, unsure
  answers are "closest information" replies rather than refusals, so the
  list stays empty.

Rates are blank, not 0%, when there were no conversations.

### Audit log

`audit_logs` records who opened which guest data: every full transcript
read (`transcript.view`) and every enquiry export (`inquiries.export`), with
the staff member's email (copied onto the row, so it outlives the account),
time and IP. The transcript page polls every 5 seconds, so a person's views
of one transcript count once per 15 minutes; exports are never deduped. The
transcript page shows "Opened by", and
`GET /api/receptionist/staff/audit?hotel_id=&conversation_id=` returns the
hotel's log, tenant-scoped. A refused (404) read is not recorded as a view.

### Export (US-8)

```
GET /api/receptionist/staff/booking-inquiries.csv?hotel_id=1&status=new
```

Honours the same status filter as the list, so "export what I am looking
at" does. UTF-8 **with a BOM**, because without it Excel on Windows renders
Devanagari as mojibake — and Windows Excel is where these files are opened.
Includes the guest's own wording, so a misparsed date is visible to whoever
acts on it; a message starting `=` is prefixed so Excel treats it as text
rather than a formula.

### Automatic escalation (US-4)

Two independent triggers, both deterministic — no model call, because the
guest whose questions are failing during a rate limit is exactly the guest
who needs a person:

- **Stated frustration** — "this is useless", "you keep saying". Fires that
  turn. Matched as *phrases*, never bare words: "the umbrella was useless"
  is not a complaint about the assistant.
- **Dead end** — three consecutive refusals, counting the one about to be
  sent, so the guest is handed over *instead of* being refused a third
  time. Catches the polite guest who would otherwise just close the tab.

Why three and not two: two unanswerable questions in a row is unremarkable.
Every false escalation interrupts a real person, and staff pulled into
three non-conversations stop trusting the queue.

`conversations.escalation_trigger` / `escalation_reason` record why, and
the dashboard shows it in the queue — "the guest asked for a person" and
"the AI decided it was failing" need different opening lines. NULL means
the guest asked. Turn it off with `CHAT_AUTO_ESCALATE=false`, or disable
just the dead-end arm with `CHAT_DEAD_END_TURNS=0`.

**This required a fix to the grounding prompt.** The model was told to
decline *in its own words*, so with Groq generating, a refusal was reported
as `intent=answer` and matched nothing. Measured live: three unanswerable
questions produced `refusal, answer, answer` and never escalated. The same
gap silently broke "yes" → escalate, which also matches the fixed strings.
The prompt now pins the exact refusal wording.

## When the AI provider fails

Every model call has a deterministic fallback, so the system keeps answering
rather than erroring. That is deliberate, and it used to be **invisible**:
booking requests quietly became refusals and Nepali questions were searched
untranslated, with nothing anywhere saying so.

Fallbacks now write `ai_requests.degraded_from` naming the provider that
failed, and the staff dashboard shows a banner:

```
GET /api/receptionist/staff/degradation?hotel_id=1&minutes=15
→ { degraded, events, last_at, providers, by_purpose }
```

Any single fallback in the window raises the banner. During light traffic
one degraded turn may be the only guest of the hour, and waiting for a rate
to look bad would hide exactly the case worth seeing.

**Deliberately running keyless is not degradation.** With
`AI_CHAT_PROVIDER=extractive` and no fast tier, the system is working as
configured, `degraded_from` stays NULL and no banner appears. A permanent
alarm is one staff would learn to ignore.

What the banner means in practice:

| Purpose | Effect on guests |
|---|---|
| `classification` | Routing falls back to keyword rules — booking requests can come back as refusals |
| `translation` | Nepali searched untranslated (Slice B measured 0.17 vs 0.52 retrieval) |
| `chat` | Replies are retrieved passages verbatim rather than written |

On the Groq free tier the usual cause is the 200,000 tokens/day cap. Rotate
`GROQ_API_KEY` and restart the backend, or wait for the daily reset.

## Other commands

```bash
make down
```

Production, step by step from an empty server:
[`docs/01-platform/DEPLOYMENT.md`](docs/01-platform/DEPLOYMENT.md).

```
make deploy-check                        # on the server: Docker, ports, RAM, disk, DNS, .env.prod
make smoke-test URL=https://... HOTEL=1  # anywhere: the live site end to end, PASS/FAIL per check
make prod-admin EMAIL=... HOTEL=1        # on the server: a login on the PRODUCTION stack
make prod-seed-demo | prod-logs | prod-status
```

```bash
make test
```

Runs the retrieval eval (`backend/tests/llm_eval/`) against real Postgres and the
real embedding model — nothing is mocked, because a mocked embedding only proves
the SQL compiles. It reports recall@3 and top-1 accuracy across English,
Devanagari and Romanized Nepali, and prints any case listed in `KNOWN_GAPS`.

## Where things stand

The current checkpoint is security and journey completion — see
`docs/product/PROJECT_MANAGEMENT.txt` for the ordered plan and release gates.

- **Slice A — Hotel setup** (done): staff enter the property profile, room types
  and rates, and policies at `/setup`. Stored in Postgres via `app/platform/`.
- **Slice B — Knowledge base** (done): text is chunked, embedded and retrieved
  from pgvector, with an eval harness covering English and Nepali.
- **Slice C — Chat (English)** (done): guest widget at `/widget`, grounded
  conversation loop, transcripts and per-call cost telemetry.
- **Slice D — Nepali support** (done): language detection, translate-before-
  retrieval, replies in the guest's language, plus deterministic small talk.
- **Slice E — Booking request collection** (done): natural-language slot
  filling into `booking_inquiries`, with deterministic date validation.
- **Human handoff + staff dashboard** (done): staff queue at `/staff`,
  transcripts, status controls, staff replies reaching the guest widget.
- **Staff accounts** (done): bcrypt passwords, JWT sessions scoped to one
  property, a login screen and route middleware. Replaces the shared token.
- **Automatic escalation, US-4** (done): stated frustration, or three dead
  ends in a row.
- **Inquiry export, US-8** (done): CSV from the dashboard.
- **Deployment** (ready, not deployed): production compose with Traefik and
  Let's Encrypt, non-root images, server bootstrap and backup scripts, and
  a runbook at `docs/01-platform/DEPLOYMENT.md`. Provisioning the VPS and
  pointing DNS need your accounts.
- **CI** (done): `.github/workflows/ci.yml` runs the suite against real
  Postgres+pgvector on every push, plus migration reversibility, schema
  drift and a committed-secret check. See `infra/ci/README.md`.
Still outstanding before a public pilot: route authorization and tenant
scoping for setup/knowledge, guest conversation capabilities, public-chat
limits, two-property isolation tests, and the fixed 30-case evaluation.
WhatsApp, availability, WebSockets, and autonomous booking confirmation are
deferred until the website journey is reliable.

Now running on Groq (`openai/gpt-oss-120b` for chat, `openai/gpt-oss-20b`
for the fast tier). Measured 440-900ms per call against the Gemini free
tier's 1.9-18.8s, which brings NFR-1's 3s target within reach for the first
time - though a full Nepali turn spends two calls, so measure before
claiming it.

## License

Copyright © 2026 AnimythStudios. All rights reserved. The source is
published for reference; no licence to use, copy, modify or distribute it is
granted. See [LICENSE](LICENSE).
