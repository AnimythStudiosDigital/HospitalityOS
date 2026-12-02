#!/usr/bin/env bash
#
# Run ON THE SERVER before the first deploy (and any time something looks
# wrong). Checks every prerequisite deploy.sh assumes, and says what to do
# about each one that fails. Changes nothing.
#
#   make deploy-check
#
# Exit status: 0 if nothing FAILed (WARNs are allowed), 1 otherwise.

set -uo pipefail

cd "$(dirname "$0")/../.."

ENV_FILE="${ENV_FILE:-.env.prod}"
fails=0
warns=0

if [ -t 1 ]; then G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; N=$'\e[0m'; else G=""; Y=""; R=""; N=""; fi
pass() { printf '  %sPASS%s  %s\n' "$G" "$N" "$1"; }
warn() { printf '  %sWARN%s  %s\n' "$Y" "$N" "$1"; [ -n "${2:-}" ] && printf '        -> %s\n' "$2"; warns=$((warns + 1)); }
fail() { printf '  %sFAIL%s  %s\n' "$R" "$N" "$1"; [ -n "${2:-}" ] && printf '        -> %s\n' "$2"; fails=$((fails + 1)); }

env_value() {
  # Last uncommented KEY=value in the env file, quotes stripped.
  grep -E "^${1}=" "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- | sed -E 's/^["'\'']//; s/["'\'']$//'
}

# --- software ----------------------------------------------------------------
echo "Software"
if [ -r /etc/os-release ]; then
  . /etc/os-release
  case "${ID:-}-${VERSION_ID:-}" in
    ubuntu-24.04|ubuntu-22.04) pass "OS: ${PRETTY_NAME}" ;;
    *) warn "OS: ${PRETTY_NAME:-unknown} - tested on Ubuntu 24.04 and 22.04 only" ;;
  esac
else
  warn "OS: not Linux (fine for a local rehearsal, not for the server)"
fi

if command -v docker >/dev/null 2>&1; then
  pass "Docker installed: $(docker --version 2>/dev/null | cut -d, -f1)"
  if docker info >/dev/null 2>&1; then
    pass "Docker is running and this user may use it"
  else
    fail "Docker is installed but this user cannot use it" \
      "log out and back in (the bootstrap added you to the docker group), or check: sudo systemctl status docker"
  fi
  if docker compose version >/dev/null 2>&1; then
    pass "Docker Compose: $(docker compose version --short 2>/dev/null)"
  else
    fail "Docker Compose plugin missing" "re-run infra/scripts/bootstrap-server.sh"
  fi
else
  fail "Docker is not installed" "run infra/scripts/bootstrap-server.sh as root first (DEPLOYMENT.md step 4)"
fi

for tool in git curl openssl; do
  command -v "$tool" >/dev/null 2>&1 && pass "$tool available" || fail "$tool missing" "sudo apt-get install -y $tool"
done

for script in infra/scripts/deploy.sh infra/scripts/backup-db.sh infra/scripts/restore-check.sh; do
  [ -x "$script" ] || fail "$script is not executable" "chmod +x $script"
done

# --- ports -------------------------------------------------------------------
echo "Ports"
listener() {
  if command -v ss >/dev/null 2>&1; then
    ss -Hltnp "sport = :$1" 2>/dev/null | head -1
  else
    lsof -nP -iTCP:"$1" -sTCP:LISTEN 2>/dev/null | sed -n 2p
  fi
}
docker_publishes() {
  # Ask Docker rather than matching process names: macOS truncates
  # "com.docker.backend" in lsof, and a redeploy finds our own Traefik here.
  docker ps --format '{{.Names}} {{.Ports}}' 2>/dev/null | grep -E ":$1->" | awk '{print $1}' | head -1
}
for port in 80 443; do
  who=$(listener "$port")
  container=$(docker_publishes "$port")
  if [ -z "$who" ] && [ -z "$container" ]; then
    pass "Port $port is free"
  elif [ -n "$container" ]; then
    pass "Port $port is held by container $container (Guestfold already running?)"
  else
    fail "Port $port is in use: $who" "stop that service (often: sudo systemctl disable --now apache2 nginx)"
  fi
done

# --- resources ---------------------------------------------------------------
echo "Resources"
if [ -r /proc/meminfo ]; then
  mem_mb=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
else
  mem_mb=$(( $(sysctl -n hw.memsize 2>/dev/null || echo 0) / 1048576 ))
fi
# Measured peaks (DEPLOYMENT.md, "Server size"), OS included: ~2.2 GB with
# two API workers, ~1.6 GB with one. Images are built by GitHub, not here.
workers=$(env_value WEB_CONCURRENCY 2>/dev/null); workers=${workers:-2}
if [ "$mem_mb" -ge 3500 ]; then pass "RAM: ${mem_mb} MB (${workers} API worker(s))"
elif [ "$mem_mb" -ge 1800 ] && [ "$workers" = "1" ]; then
  pass "RAM: ${mem_mb} MB with WEB_CONCURRENCY=1 (peak ~1.6 GB)"
  if [ -r /proc/swaps ] && [ "$(wc -l < /proc/swaps)" -le 1 ]; then
    warn "No swap on a ${mem_mb} MB server" "re-run infra/scripts/bootstrap-server.sh as root; it adds a 2 GB swap file"
  fi
elif [ "$mem_mb" -ge 1800 ]; then
  fail "RAM: ${mem_mb} MB is too little for ${workers} API workers (peak ~2.2 GB)" \
    "add WEB_CONCURRENCY=1 to .env.prod, or resize the server to 4 GB"
else fail "RAM: ${mem_mb} MB - under 2 GB even one API worker and the database do not fit" "resize the server to 4 GB"
fi

disk_gb=$(df -Pk / | awk 'NR==2 {print int($4/1048576)}')
if [ "$disk_gb" -ge 15 ]; then pass "Free disk: ${disk_gb} GB"
elif [ "$disk_gb" -ge 8 ]; then warn "Free disk: ${disk_gb} GB - images take ~3 GB, and each new version ~1 GB until pruned"
else fail "Free disk: ${disk_gb} GB" "the images need at least 8 GB free"
fi

if command -v timedatectl >/dev/null 2>&1; then
  if timedatectl show -p NTPSynchronized --value 2>/dev/null | grep -q yes; then
    pass "Clock is synchronised (HTTPS certificates need correct time)"
  else
    warn "Clock is not synchronised" "sudo timedatectl set-ntp true"
  fi
fi

if command -v ufw >/dev/null 2>&1; then
  if sudo -n ufw status 2>/dev/null | grep -q "Status: active"; then
    pass "Firewall (ufw) is active"
  else
    warn "Could not confirm the firewall is active" "as root: ufw status (the bootstrap enables it)"
  fi
fi

# --- settings ----------------------------------------------------------------
echo "Settings ($ENV_FILE)"
if [ ! -f "$ENV_FILE" ]; then
  fail "$ENV_FILE not found" "cp .env.prod.example .env.prod && chmod 600 .env.prod, then fill it in"
else
  perms=$(stat -c %a "$ENV_FILE" 2>/dev/null || stat -f %Lp "$ENV_FILE")
  [ "$perms" = "600" ] && pass "$ENV_FILE is readable only by you" \
    || warn "$ENV_FILE permissions are $perms" "chmod 600 $ENV_FILE - it holds the database password"

  domain=$(env_value DOMAIN)
  acme=$(env_value ACME_EMAIL)
  pg=$(env_value POSTGRES_PASSWORD)
  jwt=$(env_value JWT_SECRET)

  if [ -z "$domain" ]; then fail "DOMAIN is empty"
  elif echo "$domain" | grep -qE 'yourdomain|example\.(com|org|net)'; then fail "DOMAIN is still the example: $domain"
  elif echo "$domain" | grep -qE '^https?://|/'; then fail "DOMAIN must be a bare name: $domain" "e.g. chat.yourhotel.com - no https://, no slash"
  else pass "DOMAIN = $domain"
  fi

  if [ -z "$acme" ] || echo "$acme" | grep -qE 'yourdomain|example\.'; then
    fail "ACME_EMAIL is empty or still the example" "a mailbox you read; Let's Encrypt writes there about expiring certificates"
  else pass "ACME_EMAIL = $acme"
  fi

  if [ ${#pg} -ge 16 ]; then pass "POSTGRES_PASSWORD is set (${#pg} characters)"
  else fail "POSTGRES_PASSWORD is empty or shorter than 16 characters" "openssl rand -base64 36 | tr -d '/+=' | cut -c1-40"
  fi
  if [ ${#jwt} -ge 32 ]; then pass "JWT_SECRET is set (${#jwt} characters)"
  else fail "JWT_SECRET is empty or shorter than 32 characters" "openssl rand -base64 36 | tr -d '/+=' | cut -c1-40"
  fi
  [ -n "$pg" ] && [ "$pg" = "$jwt" ] && fail "POSTGRES_PASSWORD and JWT_SECRET are the same value" "generate them separately"

  [ "$(env_value COOKIE_SECURE)" = "false" ] && fail "COOKIE_SECURE=false" "delete the line; production sets it to true"

  chat=$(env_value AI_CHAT_PROVIDER); chat=${chat:-extractive}
  fast=$(env_value AI_FAST_PROVIDER); fast=${fast:-$chat}
  ai_ok=1
  for provider in $(printf '%s\n%s\n' "$chat" "$fast" | sort -u); do
    case "$provider" in
      groq) key=GROQ_API_KEY ;; gemini) key=GEMINI_API_KEY ;;
      anthropic) key=ANTHROPIC_API_KEY ;; openai) key=OPENAI_API_KEY ;;
      *) continue ;;
    esac
    if [ -z "$(env_value "$key")" ]; then
      ai_ok=0
      fail "AI provider '$provider' is set but $key is empty" \
        "paste the key, or set AI_CHAT_PROVIDER=extractive and AI_FAST_PROVIDER=none to run without AI"
    fi
  done
  if [ "$ai_ok" = 1 ]; then
    if [ "$chat" = "extractive" ]; then pass "AI: none (answers quoted from the hotel's text)"
    else pass "AI: chat=$chat fast=$fast, key present"
    fi
  fi

  grep -qE '^STAFF_API_TOKEN=' "$ENV_FILE" && warn "STAFF_API_TOKEN is no longer used" "delete the line"
  hid=$(env_value NEXT_PUBLIC_WIDGET_HOTEL_ID)
  [ -n "$hid" ] && [ "$hid" != "1" ] && warn "NEXT_PUBLIC_WIDGET_HOTEL_ID=$hid has no effect" \
    "it is fixed at 1 when GitHub builds the images; the embed snippet names its hotel anyway. Delete the line"
fi

# --- images ------------------------------------------------------------------
# deploy.sh pulls the images GitHub Actions built for THIS commit. Asked the
# way an anonymous `docker pull` asks: for a public package GHCR hands out a
# pull token to anyone; for a private one it answers 401.
echo "Images"
registry=$(env_value IMAGE_REGISTRY 2>/dev/null)
registry=${registry:-ghcr.io/animythstudiosdigital}
commit=$(git rev-parse HEAD 2>/dev/null)
if [ "${registry%%/*}" != "ghcr.io" ]; then
  warn "IMAGE_REGISTRY is $registry - not checked here"
elif [ -z "$commit" ]; then
  fail "Not a git checkout" "deploy from a clone: git clone ... /opt/hospitalityos"
else
  owner=${registry#ghcr.io/}
  ghcr_login=0
  grep -q '"ghcr.io"' "${DOCKER_CONFIG:-$HOME/.docker}/config.json" 2>/dev/null && ghcr_login=1
  for image in guestfold-backend guestfold-frontend; do
    token=$(curl -fsS --max-time 10 "https://ghcr.io/token?scope=repository:${owner}/${image}:pull" 2>/dev/null \
      | python3 -c 'import json,sys; print(json.load(sys.stdin).get("token",""))' 2>/dev/null)
    if [ -z "$token" ]; then
      if [ "$ghcr_login" = 1 ]; then
        warn "$image is private; relying on this server's ghcr.io login" "not verified here; deploy.sh will say if the login fails"
      else
        fail "$image is private, and this server is not logged in to ghcr.io" \
          "make the package public (DEPLOYMENT.md, "Before you start"), or: docker login ghcr.io"
      fi
      continue
    fi
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 -H "Authorization: Bearer $token" \
      -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json, application/vnd.docker.distribution.manifest.list.v2+json' \
      "https://ghcr.io/v2/${owner}/${image}/manifests/sha-${commit}")
    case "$code" in
      200) pass "$image is public and built for this commit (${commit:0:7})" ;;
      404) fail "$image has no build for this commit (${commit:0:7}) yet" \
             "wait for the \"Images\" workflow on GitHub to finish, or check out a commit from main" ;;
      *)   warn "$image: the registry answered HTTP $code" "check https://www.githubstatus.com, then run this again" ;;
    esac
  done
fi

# --- DNS ---------------------------------------------------------------------
echo "DNS"
domain=$(env_value DOMAIN)
if [ -n "$domain" ]; then
  resolve4() { getent ahostsv4 "$1" 2>/dev/null | awk '{print $1}' | sort -u; }
  resolve6() { getent ahostsv6 "$1" 2>/dev/null | awk '{print $1}' | grep ':' | sort -u; }
  if ! command -v getent >/dev/null 2>&1; then
    resolve4() { dig +short A "$1" 2>/dev/null | grep -E '^[0-9.]+$'; }
    resolve6() { dig +short AAAA "$1" 2>/dev/null | grep ':'; }
  fi
  a=$(resolve4 "$domain" | tr '\n' ' ' | sed 's/ $//')
  if [ -z "$a" ]; then
    fail "$domain does not resolve yet" "add an A record pointing at this server; changes can take up to an hour"
  else
    mine=$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}')
    if [ -z "$mine" ]; then
      warn "$domain -> $a (could not read this server's address to compare)"
    elif echo " $a " | grep -q " $mine "; then
      pass "$domain -> $a (this server)"
    elif echo "$mine" | grep -qE '^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.)'; then
      warn "$domain -> $a; this server's interface is private ($mine)" "check the A record equals the public IP in your provider's panel"
    else
      fail "$domain -> $a, but this server is $mine" "fix the A record; the certificate will fail otherwise"
    fi
  fi
  aaaa=$(resolve6 "$domain" | tr '\n' ' ' | sed 's/ $//')
  if [ -n "$aaaa" ]; then
    mine6=$(ip -6 route get 2606:4700:4700::1111 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}')
    if [ -n "$mine6" ] && echo " $aaaa " | grep -q " $mine6 "; then
      pass "$domain has an IPv6 record pointing here"
    else
      fail "$domain has an IPv6 (AAAA) record ($aaaa) that is not this server" \
        "delete the AAAA record; Let's Encrypt checks IPv6 first and the certificate fails"
    fi
  fi
fi

echo
if [ "$fails" -gt 0 ]; then
  printf '%s%d check(s) failed%s, %d warning(s). Fix the FAILs, then run this again.\n' "$R" "$fails" "$N" "$warns"
  exit 1
fi
printf '%sReady to deploy%s (%d warning(s)). Next: ./infra/scripts/deploy.sh\n' "$G" "$N" "$warns"
