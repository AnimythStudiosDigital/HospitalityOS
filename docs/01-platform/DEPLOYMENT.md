# Deployment runbook

Numbered steps from nothing to a pilot hotel using Guestfold on its own
website. Every step says what to run and how to know it worked. Commands are
run **on your laptop** unless the step says **on the server**.

What you end up with: one Ubuntu server running Traefik (HTTPS via Let's
Encrypt), the Next.js frontend, the FastAPI backend, Postgres with pgvector,
and Redis — all from `infra/docker/docker-compose.prod.yml`. UI and API share
one origin; only ports 80 and 443 are open.

Time: about an hour of your attention, plus DNS propagation. Meta's
WhatsApp verification (step 20) runs in parallel and takes weeks.

---

## A. Things only you can do

**1. Create the server.**
Ubuntu 24.04 LTS, **4 GB RAM** (2 GB runs out of memory: the embedding model,
Postgres and two API workers together need it), your SSH public key added at
creation. A region near your guests — Singapore is the closest low-latency
option to Nepal on both Hetzner and DigitalOcean.

| Provider | Size | Roughly |
|---|---|---|
| Hetzner CX22 | 2 vCPU, 4 GB, 40 GB | €4/month |
| DigitalOcean | 2 vCPU, 4 GB | $24/month |
| AWS Lightsail | 2 vCPU, 4 GB | $24/month |

✔ You can `ssh root@<server-ip>`.

**2. Point a domain at it.**
Add one DNS record: type `A`, name `@` (or a subdomain such as `chat`),
value = the server's IPv4. On Cloudflare, set it to **DNS only** (grey
cloud) — a proxied record intercepts the certificate challenge.

✔ `dig +short chat.yourdomain.com` prints the server's IP. Do not continue
until it does; step 7 fails without it.

**3. Get a Groq API key** (optional). Free tier at <https://console.groq.com>.
Without one Guestfold runs keyless: answers are quoted straight from the
hotel's own text, which is blunter but cannot invent anything.

---

## B. Prepare the server (once)

**4. Bootstrap it.** Installs Docker, creates the `hospitality` deploy user,
opens only SSH/80/443, enables security updates.

```bash
ssh root@<server-ip> 'bash -s' < infra/scripts/bootstrap-server.sh
```

✔ It ends with "Bootstrap complete."

**5. Fetch the code — on the server, as the deploy user.**

```bash
ssh hospitality@<server-ip>
```

```bash
git clone https://github.com/AnimythStudiosDigital/HospitalityOS.git /opt/hospitalityos && cd /opt/hospitalityos
```

**6. Write the production settings — on the server.**

```bash
cp .env.prod.example .env.prod && chmod 600 .env.prod
```

Generate the two secrets:

```bash
openssl rand -base64 36 | tr -d '/+=' | cut -c1-40
```

Run it twice, then edit `.env.prod` and set:

| Key | Value |
|---|---|
| `DOMAIN` | the name from step 2, e.g. `chat.yourdomain.com` |
| `ACME_EMAIL` | your email (Let's Encrypt expiry notices) |
| `POSTGRES_PASSWORD` | first generated secret |
| `JWT_SECRET` | second generated secret — changing it later signs everyone out |
| `COOKIE_SECURE` | `true` (leave it) |
| `GROQ_API_KEY` | from step 3, or leave empty for keyless |

If `STAFF_API_TOKEN` appears in an old copy, delete the line; it is no longer
read.

✔ `grep -cE '^(DOMAIN|ACME_EMAIL|POSTGRES_PASSWORD|JWT_SECRET)=.+' .env.prod`
prints `4`.

---

## C. First deploy

**7. Deploy — on the server.** Builds, starts Postgres, migrates, starts
everything, waits for HTTPS.

```bash
./infra/scripts/deploy.sh
```

✔ It ends with `Deployed. https://<your domain>`. A brand-new certificate
can take a minute; if it times out, run it again once before debugging.

**8. Check it from your laptop.**

```bash
curl -s https://chat.yourdomain.com/health
```

✔ `{"status":"ok", ...}` with database and redis both `ok`. Open the domain
in a browser: the Guestfold page, with a padlock.

**9. Create your own admin login — on the server.** A platform admin can
see and create every hotel. The password is generated and **printed once**;
store it in your password manager.

```bash
docker compose -f infra/docker/docker-compose.prod.yml --env-file .env.prod run --rm backend python -m app.scripts.seed_admin --email you@yourdomain.com --role platform_admin --hotel-id 0
```

✔ Sign in at `https://<domain>/staff/login`.

**10. Create the pilot hotel.** Signed in as the platform admin, open
`https://<domain>/setup`: enter the hotel's name, rooms and rates, and its
policies (check-in/out, cancellation, pets, payment). It saves as you type,
and every save republishes what the assistant knows.

✔ On a fresh server the first hotel gets id 1. Use that as `N` below; the
snippet panel at the bottom of `/staff` shows it as `data-hotel-id="1"`. (A
platform admin's dashboard opens hotel `NEXT_PUBLIC_WIDGET_HOTEL_ID`, which
is 1 by default; hotel staff always see their own.)

*(For a sales demo instead, load the fictional property with
`docker compose -f infra/docker/docker-compose.prod.yml --env-file .env.prod run --rm backend python -m app.scripts.seed_demo`;
it prints its hotel id.)*

**11. Give the hotel's staff their own login — on the server.** Scoped to
that hotel only; they cannot see any other property.

```bash
docker compose -f infra/docker/docker-compose.prod.yml --env-file .env.prod run --rm backend python -m app.scripts.seed_admin --email frontdesk@thehotel.com --hotel-id N
```

Give them the printed password in person or over a call — not by email.

**12. Fill in what guests ask about.** At `https://<domain>/staff/knowledge`,
add FAQs: breakfast, Wi-Fi, getting there, nearby places. Use "Try a
question" to check each one answers. One topic per paragraph.

✔ "Try a question" returns the right paragraph for the hotel's five most
common questions.

**13. Put the chat on the hotel's website.** Copy the snippet from the
bottom of `/staff` and paste it before `</body>` on every page of the
hotel's site:

```html
<script src="https://chat.yourdomain.com/embed.js" data-hotel-id="N" async></script>
```

No website? Share `https://<domain>/widget?hotel=N` or print it as a QR code.

Then, in `/setup`, list the hotel's site under "Websites that may show your
chat" (e.g. `www.thehotel.com`) so no other site can display it.

✔ A chat button appears in the corner of the hotel's site and answers a
question.

---

## D. Prove it before guests use it

**14. Measure the real thing.** From your laptop, ask one question and time
it. NFR-1 asks for under 3 seconds.

```bash
curl -s -o /dev/null -w '%{time_total}s\n' -H 'Content-Type: application/json' -d '{"hotel_id":N,"message":"What time is check-out?"}' https://chat.yourdomain.com/api/receptionist/chat
```

✔ Under 3 s on three tries. A Nepali question makes two model calls, so try
one of those too.

**15. Take the first backup and prove it restores — on the server.**

```bash
./infra/scripts/backup-db.sh
```

```bash
./infra/scripts/restore-check.sh
```

✔ The second command ends `OK: the dump restores and every table matches.`
It restores into a scratch database and never touches the live one.

**16. Schedule backups and get them off the box — on the server.**

```bash
crontab -e
```

Add:

```
0 3 * * * cd /opt/hospitalityos && ./infra/scripts/backup-db.sh >> /home/hospitality/backup.log 2>&1
```

Then copy `/opt/hospitalityos/backups/` somewhere else daily (your
provider's object storage, or `rsync` to another machine). A backup on the
same server dies with it. The files contain guest conversations: keep them
private.

✔ Tomorrow, `ls backups/` shows a new dump.

**17. Get told when it is down.** Create a free HTTP monitor (UptimeRobot,
Better Stack, or similar) on `https://<domain>/health`, alerting your phone.

✔ The monitor shows "up".

---

## E. Running it

**18. Deploy a new version — on the server.**

```bash
cd /opt/hospitalityos && git pull && ./infra/scripts/deploy.sh
```

Migrations run first; if one fails, the running site is not touched.

**19. Roll back — on the server.**

```bash
git log --oneline -5
```

```bash
git checkout <previous-sha> && ./infra/scripts/deploy.sh
```

This does not undo migrations. If the bad version added one, run
`docker compose -f infra/docker/docker-compose.prod.yml --env-file .env.prod run --rm backend alembic downgrade -1`
first. CI checks every migration can be reversed.

| Task | On the server |
|---|---|
| Logs | `docker compose -f infra/docker/docker-compose.prod.yml --env-file .env.prod logs -f --tail 100 backend` |
| Reset a staff password | the step 11 command plus `--reset-password` |
| Sign everyone out | change `JWT_SECRET` in `.env.prod`, then `./infra/scripts/deploy.sh` |
| Restore over the live database | **destructive** — run step 15's check first, then the restore line `backup-db.sh` prints |

**20. WhatsApp (in parallel, weeks).** Not blocked on the server, but on
Meta — start now:

1. Meta Business Account — <https://business.facebook.com>
2. Business verification (the 1–3 week wait): company registration, proof
   of address in the business's name, a business phone Meta can call, and a
   website on a matching domain — the one from step 2 counts.
3. A WhatsApp Business Platform app in the Meta developer console.
4. A dedicated phone number **not** already on the WhatsApp consumer app.
5. Message templates, approved separately (~1–2 days).

Guestfold's WhatsApp handler is not written yet; this step only removes the
wait.

---

## Verified before you run it

- The stack was dry-run locally against a throwaway domain: build, migrate,
  start, route, log in, save a hotel, retrieve. Three deploy-blocking bugs
  it found are fixed: a `localhost` API URL baked into the bundle (CI now
  greps for it), a first-deploy migration against a database that was not
  started, and `traefik:v3.2` silently discovering no routes on Docker 29
  (pinned to v3.6 — if routing ever 404s after a Docker upgrade, check this
  first).
- 1 Dec 2026: `backup-db.sh` and `restore-check.sh` run against the dev
  stack. The dump (172 KB) restored with every table's row count matching,
  83/83 embeddings present, and vector and full-text search working on the
  restored copy.
- Not verified, because it needs your server and domain: Let's Encrypt
  issuance, Traefik routing in production (including the separate router
  that lets hotels' sites frame `/widget`), and latency over a real network.

## Honest limits

- **One server, no redundancy.** Fine for a pilot; not an SLA.
- **Sessions are stateless JWTs.** Sign-out clears the cookie, but a token
  already copied elsewhere stays valid until it expires (12 h). Rotate
  `JWT_SECRET` to cut every session at once.
- **Rate limits and the login throttle live in Redis**, shared by both
  workers. If Redis is down, chat limits switch off and the login
  throttle falls back to each worker's own count. Neither ever locks
  guests or staff out.
- **No log aggregation.** Step 17 tells you it is down; finding out why is
  `docker compose logs`.
