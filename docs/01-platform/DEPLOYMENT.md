# Deployment runbook

From nothing to a pilot hotel using Guestfold on its own website, assuming
you have never set up a server. Every step says where to type, what to type,
and how to tell it worked (✔). Steps marked **laptop** run in the Terminal app
on your Mac; steps marked **server** run on the server after you connect to it.

What you end up with: one Ubuntu server running Traefik (HTTPS, with free
Let's Encrypt certificates), the Guestfold web app, its API, Postgres and
Redis, all from `infra/docker/docker-compose.prod.yml`. Only ports 80 and 443
are open to the internet.

Time: about an hour of attention, plus waiting for DNS (minutes to an hour).
The server builds nothing: GitHub Actions builds the images and the server
downloads them (about 1 GB, a few minutes).

---

## 0. Before you start

You need, on your laptop:

- This repository (you have it), and the Terminal app.
- `ssh` and `dig` — both come with macOS.

And these accounts, each a few minutes to create:

- A **cloud provider** (Hetzner or DigitalOcean) — step 2.
- A **domain registrar** where you own or buy a domain (Namecheap,
  Cloudflare, Porkbun...) — step 3.
- Optional: **Groq**, for AI-written answers — step 4.

**Once, for the whole GitHub organisation: make the images public.** The
server downloads the app as two images that GitHub Actions builds
(`guestfold-backend` and `guestfold-frontend`). GitHub creates a new
image package as **private**, even for a public repository, and a server
cannot download a private one without a login. Measured 2 Dec: both were
private, and an anonymous pull was refused (`unauthorized`).

An owner of the AnimythStudiosDigital organisation, in a browser:
<https://github.com/orgs/AnimythStudiosDigital/packages> → **guestfold-backend**
→ **Package settings** → **Danger Zone** → **Change visibility** →
**Public**, typing the name to confirm. Then the same for
**guestfold-frontend**. Every later build keeps the setting.

The images hold the same code as the public repository and no settings:
the database password, signing secret and AI key live only in `.env.prod`
on the server. `make deploy-check` (step 8) confirms the server can
download them.

The alternative is to keep them private and log the server in: a GitHub
personal access token (classic) with only the `read:packages` scope, then
on the server `docker login ghcr.io -u YOUR_GITHUB_USERNAME` with the token
as the password. That puts a GitHub credential on the server, stored
base64-encoded (not encrypted) in `~/.docker/config.json`, and deploys
stop working the day it expires.

---

## A. Things only you can do

**1. Make an SSH key — laptop.** It is how the server will recognise you
instead of a password. Skip if `ls ~/.ssh/id_ed25519.pub` already shows a file.

```bash
ssh-keygen -t ed25519 -C "guestfold-server"
```

Press Enter three times (default place, no passphrase - or set one if you
prefer). Then print the public half, which is safe to share:

```bash
cat ~/.ssh/id_ed25519.pub
```

✔ One line starting `ssh-ed25519`. Copy it; step 2 asks for it.

**2. Create the server.** In your provider's console, create a server with:

| Setting | Choose |
|---|---|
| Image / OS | **Ubuntu 24.04 LTS** |
| Size | **2 vCPU, 4 GB RAM, 40 GB+ SSD**, x86 (see "Server size" below) |
| Region | **Singapore** — the closest low-latency region to Nepal |
| SSH key | paste the line from step 1 |
| Extras | none needed; backups are handled by Guestfold itself |

Pick an **x86 (Intel/AMD)** plan, not Arm: the images are built for amd64
only (Hetzner's CAX line, AWS Graviton and Oracle Ampere are Arm). Check
current prices on the providers' sites. Note the server's **IPv4 address** when it is created.

✔ This connects (type `yes` at the "authenticity of host" question, once):

```bash
ssh root@SERVER_IP
```

Type `exit` to leave.

**3. Point a name at it.** At your domain registrar, open the DNS settings
for your domain and add one record:

| Type | Name / Host | Value / Points to | TTL |
|---|---|---|---|
| `A` | `chat` | the server's IPv4 address | default |

That makes `chat.yourdomain.com` (use any word instead of `chat`). Also:

- **Delete any `AAAA` record for that same name** unless it is this server's
  IPv6 address — Let's Encrypt tries IPv6 first and fails on a wrong one.
- On **Cloudflare**, set the record to **DNS only** (grey cloud), not proxied.

✔ From the laptop, this prints the server's IP (may take a few minutes):

```bash
dig +short chat.yourdomain.com
```

**4. Optional: a Groq key.** At <https://console.groq.com>, sign in, open
**API Keys**, create one, and copy it somewhere safe (you see it once).
Without a key Guestfold still works: answers are quoted from the hotel's own
text — blunter, free, and it cannot invent anything.

---

## B. Prepare the server (once)

**5. Bootstrap it — laptop, from this repository's folder.** Installs Docker,
`git`, `make`, creates a `hospitality` user for deploying, turns on the
firewall (SSH, 80, 443 only) and automatic security updates.

```bash
cd ~/WorkSpace/BigProject/2026-08_HospitalityOS
```

```bash
ssh root@SERVER_IP 'bash -s' < infra/scripts/bootstrap-server.sh
```

✔ It ends with "Bootstrap complete." From now on, connect as the deploy user,
not root.

**6. Fetch the code — server.**

```bash
ssh hospitality@SERVER_IP
```

```bash
git clone https://github.com/AnimythStudiosDigital/HospitalityOS.git /opt/hospitalityos && cd /opt/hospitalityos
```

✔ `ls` shows `Makefile`, `backend`, `frontend`, `infra`...

**7. Write the settings — server.**

```bash
cp .env.prod.example .env.prod && chmod 600 .env.prod
```

Make the two secrets — run this twice and keep both lines of output:

```bash
openssl rand -base64 36 | tr -d '/+=' | cut -c1-40
```

Open the file in the `nano` editor:

```bash
nano .env.prod
```

Use the arrow keys to move. Fill in the four REQUIRED values at the top:

| Setting | What to put |
|---|---|
| `DOMAIN` | the name from step 3, e.g. `chat.yourdomain.com` (no `https://`) |
| `ACME_EMAIL` | your real email address |
| `POSTGRES_PASSWORD` | the first secret |
| `JWT_SECRET` | the second secret |

For AI: leave block (a) as it is for no AI. For Groq, follow block (b) in the
file: delete the two block-(a) lines, remove the `# ` in front of the five
block-(b) lines, and paste your key after `GROQ_API_KEY=`.

Save with **Ctrl+O** then **Enter**; quit with **Ctrl+X**.

**8. Check everything before deploying — server.**

```bash
make deploy-check
```

It tests Docker, free ports, memory, disk, the clock, your settings file,
whether this server can download the images for this commit, and your DNS
record, and for each problem says what to do. Fix and re-run until
it ends with **Ready to deploy**.

---

## C. First deploy

**9. Deploy — server.** Downloads the images built for this exact commit,
prepares the database, starts everything and waits for HTTPS. If it says it
could not pull the images, the commit is newer than its images: wait for
the "Images" workflow on GitHub to go green (a few minutes) and run it again.

```bash
./infra/scripts/deploy.sh
```

✔ It ends with `Deployed. https://chat.yourdomain.com`. A brand-new
certificate can take a minute; if it times out, run it once more.

**10. Create your own admin login — server.** Sees and manages every hotel.
The password is printed **once** — save it in your password manager.

```bash
make prod-admin EMAIL=you@yourdomain.com HOTEL=0 ROLE=platform_admin
```

(Use a real email address; addresses at `.test` or `example.com` are refused.)

✔ Sign in at `https://chat.yourdomain.com/staff/login`.

**11. Create the pilot hotel — browser.** Open
`https://chat.yourdomain.com/setup`. Enter the hotel's name, rooms and rates,
and policies (check-in/out, cancellation, pets, payment). It saves as you
type, and each save updates what the assistant knows. Under **Websites that
may show your chat**, enter the hotel's own website (e.g. `www.thehotel.com`)
so no other site can display it.

✔ The first hotel on a new server is hotel **1** — the snippet at the bottom
of `/staff` shows `data-hotel-id="1"`. That number is `N` below.

*(For a sales demo instead: `make prod-seed-demo` loads the fictional
Juniper House and prints its hotel number.)*

**12. Give the hotel's staff their login — server.** They see only their
hotel.

```bash
make prod-admin EMAIL=frontdesk@thehotel.com HOTEL=1
```

Give them the printed password in person or by phone — not by email.

**13. Teach it what guests ask — browser.** At `/staff/knowledge`, add FAQs:
breakfast, Wi-Fi, getting there, nearby places. One topic per paragraph. Use
**Try a question** to check each one comes back.

**14. Put the chat on the hotel's website.** Copy the snippet from the bottom
of `/staff`, and paste it just before `</body>` on every page of the hotel's
site (or send it to whoever manages that site):

```html
<script src="https://chat.yourdomain.com/embed.js" data-hotel-id="1" async></script>
```

No website? Share `https://chat.yourdomain.com/widget?hotel=1`, or print it
as a QR code for reception.

---

## D. Prove it before guests use it

**15. Run the smoke test — laptop, from this repository's folder.**

```bash
make smoke-test URL=https://chat.yourdomain.com HOTEL=1
```

It asks for a staff email and password (the hotel login from step 12), then
checks: a valid HTTPS certificate, http→https redirect, the landing page, the
API and database, the guest chat page and embed script, a guest question
answered from the hotel's knowledge, staff sign-in (with a secure,
script-proof session), that a website not on the allowlist cannot show the
chat, and the security headers.

✔ `All checks passed.` Each FAIL line says what to fix.

**16. Check the speed — laptop.** The target is an answer in under 3 seconds.

```bash
curl -s -o /dev/null -w '%{time_total}s\n' -H 'Content-Type: application/json' -d '{"hotel_id":1,"message":"What time is check-out?"}' https://chat.yourdomain.com/api/receptionist/chat
```

✔ Under 3 s on three tries. With Groq, also try a Nepali question — it makes
two model calls.

**17. First backup, and prove it restores — server.**

```bash
./infra/scripts/backup-db.sh
```

```bash
./infra/scripts/restore-check.sh
```

✔ The second ends `OK: the dump restores and every table matches.` It uses a
scratch copy and never touches the live database.

**18. Back up every night — server.**

```bash
crontab -e
```

The first time, it asks which editor: type `1` (nano) and Enter. Go to the
bottom of the file, paste this line, then save (Ctrl+O, Enter) and quit
(Ctrl+X):

```
0 3 * * * cd /opt/hospitalityos && ./infra/scripts/backup-db.sh >> /home/hospitality/backup.log 2>&1
```

**Close stale conversations — server.** Add under the backup line:

```
15 3 * * * cd /opt/hospitalityos && make prod-conversations-expire >> /home/hospitality/expire.log 2>&1
```

Daily, it resolves conversations nobody will act on, counting days since
the last message: staff answered and the guest never wrote back for 7 days
-> `no_reply`; a guest waited for a person and nobody replied for 14 days
-> `unanswered`, counted as a miss in analytics. A guest waiting 3 days is
flagged `overdue` in the queue first. Staff cannot choose either
resolution, and each run that closes anything leaves an audit row. The
three numbers are STALE_* settings in `.env.prod`.

**Transcript retention (optional, per hotel).** A hotel can choose how
long closed conversations keep what the guest and the assistant wrote:
`PUT /api/platform/hotels/{id}/retention` with
`{"transcript_retention_days": 90}` (7 to 3650; `null` keeps them), as
that hotel's admin. Nothing happens until the nightly job runs — add it
under the backup line:

```
30 3 * * * cd /opt/hospitalityos && make prod-transcripts-purge >> /home/hospitality/retention.log 2>&1
```

It removes the messages, attachments, the guest's number and the guest
record from closed conversations past the limit, and keeps the
conversation row, its outcome and its model costs. Open conversations and
unfinished booking inquiries are never touched. Each run that removes
anything leaves an audit row. **Backups still hold removed transcripts for
`KEEP_DAYS` (14 by default)**, so a guest's words are truly gone after
retention + 14 days; tell a hotel that, not just the retention number.

A backup that only lives on the server dies with it. Once a week, copy them
to your laptop — **laptop**:

```bash
mkdir -p ~/guestfold-backups && scp 'hospitality@SERVER_IP:/opt/hospitalityos/backups/*.sql.gz' ~/guestfold-backups/
```

They contain guest conversations: keep that folder private.

✔ Tomorrow, `ls /opt/hospitalityos/backups` on the server shows a new file.

**19. Get told when it is down.** Create a free monitor at UptimeRobot or
Better Stack for `https://chat.yourdomain.com/health/ready`, alerting your
phone.

✔ The monitor shows "up".

---

## E. Running it

**20. Deploy a new version — server.**

```bash
cd /opt/hospitalityos && git pull && ./infra/scripts/deploy.sh
```

Wait until the "Images" workflow for that commit is green on GitHub first;
`deploy.sh` stops without touching the site if its images are not there yet.
Database changes run first; if one fails, the running site is not touched.
Run `make smoke-test ...` from the laptop afterwards.

**21. Roll back — server.**

```bash
git log --oneline -5
```

```bash
git checkout PREVIOUS_COMMIT && ./infra/scripts/deploy.sh
```

`PREVIOUS_COMMIT` must be one that was on `main`: those are the commits
GitHub built images for, and they are kept.

This does not undo database changes. If the bad version added one, first:
`docker compose -f infra/docker/docker-compose.prod.yml --env-file .env.prod run --rm backend alembic downgrade -1`
(CI checks that every change can be undone). Return to normal with
`git checkout main`.

| Task | On the server |
|---|---|
| Is everything running? | `make prod-status` |
| Logs | `make prod-logs` (or `SERVICE=frontend`, `traefik`) — Ctrl+C to stop |
| New staff login / reset a password | step 12's command (add `ARGS=--reset-password` to reset) |
| Sign everyone out | change `JWT_SECRET` in `.env.prod`, then `./infra/scripts/deploy.sh` |
| Check prerequisites again | `make deploy-check` |
| Restore over the live database | **destructive** — run step 17's check first, then the restore line `backup-db.sh` prints |

**22. WhatsApp (in parallel, weeks).** Blocked on Meta, not on the server —
start now: a Meta Business Account (<https://business.facebook.com>),
business verification (company registration, proof of address, a business
phone, and a website on a matching domain — step 3's counts), a WhatsApp
Business Platform app, a phone number **not** already on WhatsApp, and
approved message templates.

Once Meta is done, on the server (the handler is built and tested against a
mocked Meta; it has not yet met the real one):

1. In `.env.prod`: `WHATSAPP_VERIFY_TOKEN` (any value you choose),
   `WHATSAPP_APP_SECRET` (Meta app > Settings > Basic) and
   `WHATSAPP_ACCESS_TOKEN` (a system-user token with
   `whatsapp_business_messaging`). Then `./infra/scripts/deploy.sh`.
2. In the Meta app, WhatsApp > Configuration: callback URL
   `https://YOUR_DOMAIN/api/channels/whatsapp/webhook`, the same verify
   token, and subscribe to the `messages` field.
3. Route the number to its hotel, with the number's **phone_number_id**
   (WhatsApp > API Setup), not the phone number:
   `make prod-whatsapp-number HOTEL=1 NUMBER_ID=...`
4. Every 5 minutes, from cron, answer anything left unanswered and resend
   replies that failed for a retryable reason:
   `*/5 * * * * cd /opt/hospitalityos && make prod-channels-retry >> /var/log/guestfold-retry.log 2>&1`
5. Send the number a message from your own phone. It should answer within
   seconds, and the conversation should appear in the staff dashboard.

Free-form replies are only possible within 24 hours of the guest's last
message. Outside it, a reply (usually a staff member's, written late) can
only reach the guest through a template Meta has approved. Without one, the
reply is not sent and the transcript says why. With one, the reply is
**held**, the guest gets the template asking them to write back, and every
reply held for them is sent the moment they do: a tap on the button, or any
message. One template per wait, however many replies pile up. Meta charges
for each (a "utility" conversation); everything inside the window is free.

To turn it on, in WhatsApp Manager > Message templates, create in each
hotel's WhatsApp Business Account:

- Category **Utility**, name e.g. `guestfold_reply_waiting`, language English.
- Body, with exactly one variable (the hotel's name is put in it):
  `Hello from {{1}}. We have replied to your message, but WhatsApp only lets
  us send it after you write to us again. Tap below or send any message to
  see our reply.`
- One **quick reply** button: `Show reply`.

Once approved, set `WHATSAPP_REOPEN_TEMPLATE=guestfold_reply_waiting` and
deploy. If you add translations, map guest languages to Meta's codes, e.g.
`WHATSAPP_REOPEN_TEMPLATE_LANGUAGES={"en": "en", "ne_devanagari": "ne"}`:
check Meta's list first; a language it does not offer cannot be added, and
those guests get the English one.

Photos, voice notes, videos and documents guests send are downloaded right
after the guest is answered (Meta's download links expire within minutes)
and kept in Postgres for staff, up to `WHATSAPP_MEDIA_MAX_BYTES` (16 MB) a
file. The staff transcript lists each one with a link; opening it needs a
staff session for that hotel and is written to the audit log. Photos, audio
and video open in the browser; every other file type downloads, never
renders. A download that fails for a temporary reason is retried by
`channels-retry`. They are guests' personal data, they make the database
(and its backups) bigger, and nothing deletes them yet except deleting the
conversation or hotel. Set `WHATSAPP_MEDIA_DOWNLOAD=false` to keep none:
staff then see only "[image]" and the caption.

Each guest number is limited per hotel (`WHATSAPP_PER_SENDER_PER_MINUTE`,
default 10, and `..._PER_HOUR`, default 60), and WhatsApp counts toward
the same hourly per-hotel ceiling as the web chat. A message over a limit
is still recorded in the conversation, but no model runs; the guest is
told once per window to wait and send again.

---

## Server size

The server only RUNS the images; GitHub Actions builds them
(`.github/workflows/images.yml`). Measured 2 Dec 2026 on the full production
stack, sampled every second, peak values with the search model loaded and
200 guest turns (English, Romanized and Devanagari) at 8 at a time:

| | 2 API workers (default) | 1 API worker |
|---|---|---|
| API (each worker holds its own search model) | 1,285 MB | 643 MB |
| Postgres (demo hotel + test chats) | 121 MB | 121 MB |
| Web app, Traefik, Redis together | 79 MB | 79 MB |
| **Stack total** | **1,480 MB** | **840 MB** |
| One-off job running beside it (`make prod-seed-demo`, migrations) | +330 MB | +330 MB |

Not measured, estimated: Ubuntu 24.04 plus Docker itself, about 400 MB.
Measured on an Arm laptop; the x86 server runs the same Python and model.

So the worst moment - the site running while a one-off job imports
knowledge - is about **2.2 GB with two workers** and **1.6 GB with one**,
including the OS. A redeploy no longer adds a build on top. The worker
count is `WEB_CONCURRENCY` in `.env.prod` (default 2); each worker is a
full copy of the search model, so it is the one memory setting that
matters. One worker answered all 200 test turns, slowest 0.98 s.

Disk: the images are about 2.8 GB unpacked, with nothing built on the
server. A nightly backup for one hotel is well under 1 MB compressed.

- **Recommended: 2 vCPU, 4 GB RAM, 40 GB SSD, x86, Ubuntu 24.04 LTS.** Two
  workers with about 1.8 GB to spare at the worst moment. Comfortable for
  the pilot and for several hotels: hotels share the workers, and each adds
  only its rows and search passages to Postgres.
- **Minimum: 2 GB RAM, 25 GB SSD**, with `WEB_CONCURRENCY=1` in `.env.prod`.
  About 0.4 GB spare at the worst moment, so `bootstrap-server.sh` adds a
  2 GB swap file on servers under 4 GB as a safety net. Fine for one pilot
  hotel. Not measured on a single vCPU; search runs on the CPU, so take 2.
- `make deploy-check` passes 4 GB, passes 2 GB only with
  `WEB_CONCURRENCY=1`, and refuses less.

## Verified before you run it

- **1 Dec 2026, full production rehearsal on a laptop:** the real
  `deploy.sh` against `docker-compose.prod.yml`, Traefik included, with a
  fake domain (`guestfold.test`) and Traefik's self-signed certificate.
  `make smoke-test` passed every check (certificate skipped: self-signed),
  including the per-hotel embed allowlist fetched by the web app over the
  internal Docker network, an `X-Forwarded-For` header forged by the client
  being discarded by Traefik, http→https, HSTS and frame denial on staff
  pages. It found and fixed: deploy scripts not marked executable in git
  (`./infra/scripts/deploy.sh` would have said "permission denied" on the
  server, and the nightly backup would have failed silently), the API image
  depending on the checkout's file permissions, a `make` that a fresh Ubuntu
  does not have, `make seed-admin` aiming at the development stack, and an
  AI provider without a key leaving a permanent "degraded" banner.
- Earlier dry run: a `localhost` API URL baked into the web bundle (CI now
  checks), a first-deploy migration against a database that had not
  started, and `traefik:v3.2` finding no routes on Docker 29 (pinned to
  v3.6 — if routing ever 404s after a Docker upgrade, look there first).
- `backup-db.sh` and `restore-check.sh`: a real dump restored with every
  table matching and search working on the restored copy.
- **Only the real server can verify:** that Let's Encrypt issues the
  certificate for your domain, and the speed over a real network (step 16).

## Honest limits

- **One server, no redundancy.** Fine for a pilot; not an SLA.
- **Sessions are stateless JWTs.** Sign-out clears the cookie, but a token
  already copied elsewhere stays valid until it expires (12 h). Rotate
  `JWT_SECRET` to cut every session at once.
- **Rate limits and the login throttle live in Redis**, shared by both
  workers. If Redis is down, chat limits switch off and the login
  throttle falls back to each worker's own count. Neither ever locks
  guests or staff out.
- **No log aggregation.** Step 19 tells you it is down; finding out why is
  `make prod-logs`.
