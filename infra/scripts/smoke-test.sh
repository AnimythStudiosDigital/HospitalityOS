#!/usr/bin/env bash
#
# After a deploy: check the LIVE site end to end, from anywhere (your laptop
# or the server). Prints PASS / FAIL per check; exits 1 if any failed.
# Changes nothing except starting one short guest conversation.
#
#   ./infra/scripts/smoke-test.sh https://chat.yourhotel.com 1
#   make smoke-test URL=https://chat.yourhotel.com HOTEL=1
#
# The hotel id is the number in the embed snippet on /staff.
#
# Staff sign-in is checked with a real account. It asks for the email and
# password (the password is not echoed), or reads SMOKE_EMAIL and
# SMOKE_PASSWORD from the environment. Leave the email empty to skip it.
#
# Optional: SMOKE_QUESTION="..." - a question the hotel's knowledge answers
# (default: "What time is check-out?").
#
# Rehearsal only, against a local stack with a fake domain and a self-signed
# certificate: RESOLVE=127.0.0.1 INSECURE=1. Never on the real site - the
# certificate check is the first thing that must pass there.

set -uo pipefail

URL="${1:-}"
HOTEL="${2:-}"
if [ -z "$URL" ] || [ -z "$HOTEL" ]; then
  echo "usage: $0 https://your.domain HOTEL_ID" >&2
  exit 2
fi
URL="${URL%/}"
HOST=$(echo "$URL" | sed -E 's#^https?://##; s#/.*##')
QUESTION="${SMOKE_QUESTION:-What time is check-out?}"
PROBE_ORIGIN="https://not-on-the-allowlist.invalid"

CURL=(curl -sS --max-time 20)
if [ -n "${RESOLVE:-}" ]; then
  CURL+=(--resolve "${HOST}:443:${RESOLVE}" --resolve "${HOST}:80:${RESOLVE}")
fi
[ "${INSECURE:-}" = "1" ] && CURL+=(--insecure)

if [ -t 1 ]; then G=$'\e[32m'; R=$'\e[31m'; Y=$'\e[33m'; N=$'\e[0m'; else G=""; R=""; Y=""; N=""; fi
fails=0
pass() { printf '%sPASS%s  %s\n' "$G" "$N" "$1"; }
fail() { printf '%sFAIL%s  %s\n' "$R" "$N" "$1"; [ -n "${2:-}" ] && printf '      %s\n' "$2"; fails=$((fails + 1)); }
skip() { printf '%sSKIP%s  %s\n' "$Y" "$N" "$1"; }

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

json() {  # json FILE 'python expression on d'
  python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print($2)" "$1" 2>/dev/null
}

echo "Smoke test: $URL (hotel $HOTEL)"
echo

# 1. HTTPS ---------------------------------------------------------------------
if [ "${INSECURE:-}" = "1" ]; then
  skip "HTTPS certificate (INSECURE=1 rehearsal - self-signed accepted)"
else
  if curl -sS --max-time 20 ${RESOLVE:+--resolve "${HOST}:443:${RESOLVE}"} -o /dev/null "$URL/health" 2>"$TMP/tls"; then
    expiry=$(echo | openssl s_client -connect "${RESOLVE:-$HOST}:443" -servername "$HOST" 2>/dev/null \
      | openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2)
    pass "HTTPS certificate is valid${expiry:+ (expires $expiry)}"
  else
    fail "HTTPS certificate is not valid" "$(head -1 "$TMP/tls")"
  fi
fi

code=$("${CURL[@]}" -o /dev/null -w '%{http_code} %{redirect_url}' "http://${HOST}/" 2>/dev/null)
case "$code" in
  30[1278]\ https://*) pass "Plain http:// redirects to https://" ;;
  *) fail "Plain http:// does not redirect to https://" "got: $code" ;;
esac

# 2. Landing page and health ----------------------------------------------------
code=$("${CURL[@]}" -o "$TMP/home" -w '%{http_code}' "$URL/")
if [ "$code" = "200" ] && grep -q "Guestfold" "$TMP/home"; then pass "Landing page is up"
else fail "Landing page" "HTTP $code"
fi

code=$("${CURL[@]}" -o "$TMP/ready" -w '%{http_code}' "$URL/health/ready")
if [ "$code" = "200" ]; then pass "API, database and Redis are ready"
else fail "Readiness" "HTTP $code: $(head -c 200 "$TMP/ready")"
fi

# 3. Widget --------------------------------------------------------------------
code=$("${CURL[@]}" -D "$TMP/widget.h" -o "$TMP/widget" -w '%{http_code}' "$URL/widget?hotel=$HOTEL")
if [ "$code" = "200" ] && grep -qi "<html" "$TMP/widget"; then pass "Guest chat page loads"
else fail "Guest chat page" "HTTP $code"
fi
code=$("${CURL[@]}" -o "$TMP/embed.js" -w '%{http_code}' "$URL/embed.js")
if [ "$code" = "200" ] && grep -q "hospitalityos:close" "$TMP/embed.js"; then pass "Embed script (embed.js) is served"
else fail "Embed script" "HTTP $code"
fi
code=$("${CURL[@]}" -o "$TMP/hotel" -w '%{http_code}' "$URL/api/receptionist/hotels/$HOTEL/public")
if [ "$code" = "200" ]; then pass "Hotel $HOTEL exists: $(json "$TMP/hotel" "d['name']")"
else fail "Hotel $HOTEL" "HTTP $code - is the id right? It is in the embed snippet on /staff."
fi

# 4. A guest gets a grounded answer --------------------------------------------
body=$(python3 -c 'import json,sys; print(json.dumps({"hotel_id": int(sys.argv[1]), "message": sys.argv[2]}))' "$HOTEL" "$QUESTION")
code=$("${CURL[@]}" -o "$TMP/chat" -w '%{http_code}' -H 'Content-Type: application/json' -d "$body" "$URL/api/receptionist/chat")
if [ "$code" = "200" ]; then
  intent=$(json "$TMP/chat" "d['intent']")
  cites=$(json "$TMP/chat" "len(d['citations'])")
  if [ "$intent" = "answer" ] && [ "${cites:-0}" -gt 0 ]; then
    pass "Guest question answered from the hotel's knowledge ($cites source(s))"
  else
    fail "Guest question was not answered from knowledge" \
      "intent=$intent sources=$cites. Ask something the knowledge base covers: SMOKE_QUESTION=\"...\""
  fi
else
  fail "Guest chat" "HTTP $code: $(head -c 200 "$TMP/chat")"
fi

# 5. Staff sign-in -------------------------------------------------------------
email="${SMOKE_EMAIL-}"
password="${SMOKE_PASSWORD-}"
if [ -z "$email" ] && [ -t 0 ]; then
  read -r -p "Staff email to test sign-in (empty to skip): " email
fi
if [ -n "$email" ] && [ -z "$password" ] && [ -t 0 ]; then
  read -r -s -p "Password: " password; echo
fi
if [ -z "$email" ]; then
  skip "Staff sign-in (no email given)"
else
  body=$(python3 -c 'import json,sys; print(json.dumps({"email": sys.argv[1], "password": sys.argv[2]}))' "$email" "$password")
  code=$("${CURL[@]}" -D "$TMP/login.h" -o /dev/null -w '%{http_code}' -c "$TMP/jar" \
    -H 'Content-Type: application/json' -d "$body" "$URL/api/auth/login")
  cookie=$(grep -i '^set-cookie: hos_staff_session=' "$TMP/login.h" | tr 'A-Z' 'a-z')
  if [ "$code" != "200" ]; then
    fail "Staff sign-in" "HTTP $code - wrong email or password, or the account is not created yet"
  elif ! echo "$cookie" | grep -q httponly || ! echo "$cookie" | grep -q secure; then
    fail "Staff sign-in works, but the session cookie is not HttpOnly + Secure"
  else
    code=$("${CURL[@]}" -o "$TMP/me" -w '%{http_code}' -b "$TMP/jar" "$URL/api/auth/me")
    if [ "$code" = "200" ]; then pass "Staff sign-in works (HttpOnly, Secure session for $(json "$TMP/me" "d['user']['email']"))"
    else fail "Signed in, but the session is not accepted" "GET /api/auth/me: HTTP $code"
    fi
  fi
fi

# 6. Embedding ------------------------------------------------------------------
fa=$(grep -i '^content-security-policy:' "$TMP/widget.h" | tr -d '\r' | sed -E 's/.*frame-ancestors ([^;]*).*/\1/I')
if [ -z "$fa" ]; then
  fail "The guest chat sends no frame-ancestors policy"
elif echo " $fa " | grep -qE " \* "; then
  fail "Any website can embed hotel $HOTEL's chat" \
    "list the hotel's own site under Setup -> 'Websites that may show your chat'"
elif echo " $fa " | grep -qF " $PROBE_ORIGIN "; then
  fail "The allowlist lets $PROBE_ORIGIN embed the chat"
else
  pass "A site not on the allowlist cannot embed the chat (allowed: $fa)"
fi

code=$("${CURL[@]}" -D "$TMP/staff.h" -o /dev/null -w '%{http_code}' "$URL/staff/login")
if grep -qi '^x-frame-options: deny' "$TMP/staff.h"; then pass "Staff pages cannot be framed by other sites"
else fail "Staff pages are missing X-Frame-Options: DENY"
fi
if grep -qi '^strict-transport-security:' "$TMP/staff.h"; then pass "HSTS is on"
else fail "HSTS header missing"
fi

echo
if [ "$fails" -gt 0 ]; then
  printf '%s%d check(s) failed.%s\n' "$R" "$fails" "$N"
  exit 1
fi
printf '%sAll checks passed.%s\n' "$G" "$N"
