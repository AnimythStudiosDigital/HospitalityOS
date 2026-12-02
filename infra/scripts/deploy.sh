#!/usr/bin/env bash
#
# Deploy the current checkout on the server.
#
#   cd /opt/hospitalityos && ./infra/scripts/deploy.sh
#
# Ordering is the whole point of this script:
#
#   1. pull images         - a missing image must not take the site down
#   2. run migrations      - once, in a one-off container, never racing
#   3. start the new app   - only after the schema is ready
#   4. verify              - and say plainly if it did not come up
#
# The dev image runs `alembic upgrade head` in its CMD so `make dev` just
# works. The production image deliberately does not: with more than one
# replica that is N containers migrating the same database simultaneously.

set -euo pipefail

cd "$(dirname "$0")/../.."

COMPOSE="docker compose -f infra/docker/docker-compose.prod.yml --env-file .env.prod"

fail() { echo "error: $*" >&2; exit 1; }

[ -f .env.prod ] || fail ".env.prod not found. Copy .env.prod.example and fill it in."

# Fail before touching anything if a required secret is blank. Finding out
# from a 503 after the old containers are gone is a worse way to learn it.
for key in DOMAIN ACME_EMAIL POSTGRES_PASSWORD JWT_SECRET; do
  value=$(grep -E "^${key}=" .env.prod | head -1 | cut -d= -f2- || true)
  [ -n "$value" ] || fail "$key is empty in .env.prod"
done

if grep -qE '^STAFF_API_TOKEN=' .env.prod; then
  echo "NOTE: STAFF_API_TOKEN is no longer read - the shared staff token was"
  echo "      removed; staff sign in with their own accounts. Delete the line."
fi

# The images for EXACTLY this checkout. GitHub Actions builds them for every
# commit on main (.github/workflows/images.yml); the server only pulls, so it
# needs neither build tools nor the memory `next build` takes.
#
# BUILD_LOCALLY=1 builds here instead: for the local rehearsal, or if the
# registry is unreachable. It needs about 0.8 GB of RAM on top of the stack.
IMAGE_TAG="sha-$(git rev-parse HEAD)"
export IMAGE_TAG
if [ "${BUILD_LOCALLY:-}" = "1" ]; then
  echo "==> 1/5  Building images here (BUILD_LOCALLY=1)"
  $COMPOSE build
else
  echo "==> 1/5  Pulling images for commit $(git rev-parse --short HEAD)"
  if ! pull_log=$($COMPOSE pull backend frontend 2>&1); then
    echo "$pull_log" >&2
    echo >&2
    if echo "$pull_log" | grep -qiE 'denied|unauthorized'; then
      # GHCR answers "denied" for a PRIVATE package, whatever the tag.
      echo "error: the registry refused access: the images are private." >&2
      echo "  Make them public once (DEPLOYMENT.md, "Before you start"), or log this server" >&2
      echo "  in: docker login ghcr.io. The running site was not touched." >&2
    else
      echo "error: could not pull the images for this commit." >&2
      echo "  GitHub Actions builds them a few minutes after a commit reaches main." >&2
      echo "  Check the \"Images\" workflow:" >&2
      echo "    https://github.com/AnimythStudiosDigital/HospitalityOS/actions/workflows/images.yml" >&2
      echo "  When it is green, run this again. The running site was not touched." >&2
    fi
    exit 1
  fi
  echo "$pull_log" | tail -2
fi

echo "==> 2/5  Starting the database"
# Postgres must be up and healthy BEFORE migrations. An earlier version of
# this script ran the migration with --no-deps, so on a FIRST deploy -
# when nothing is running yet - alembic came up against a database that
# was not there. It worked on every redeploy and failed on the one deploy
# that mattered.
$COMPOSE up -d postgres redis

echo "    waiting for postgres"
for _ in $(seq 1 30); do
  $COMPOSE exec -T postgres pg_isready -q 2>/dev/null && break
  sleep 2
done
$COMPOSE exec -T postgres pg_isready -q 2>/dev/null \
  || fail "postgres did not become ready. Check: $COMPOSE logs postgres"

echo "==> 3/5  Running migrations"
# A one-off container that exits when alembic does, so a failure here
# stops the deploy with the old app containers still serving.
$COMPOSE run --rm backend alembic upgrade head \
  || fail "migrations failed. The running site was not touched."

echo "==> 4/5  Starting services"
$COMPOSE up -d --remove-orphans

echo "==> 5/5  Waiting for health"
domain=$(grep -E '^DOMAIN=' .env.prod | head -1 | cut -d= -f2-)
# LOCAL DRY RUN ONLY: LOCAL_RESOLVE=127.0.0.1 sends the health check to this
# machine and accepts Traefik's self-signed certificate, for rehearsing a
# deploy with a fake domain. Never set on the server: there the check must
# go through real DNS and a real certificate, or it proves nothing.
curl_opts=()
if [ -n "${LOCAL_RESOLVE:-}" ]; then
  curl_opts=(--resolve "${domain}:443:${LOCAL_RESOLVE}" --insecure)
fi
for i in $(seq 1 30); do
  if curl -fsS --max-time 5 "${curl_opts[@]}" "https://${domain}/health" >/dev/null 2>&1; then
    # What is running now. The make prod-* targets read it, so a one-off
    # `make prod-admin` runs the deployed code, not whatever was pulled last.
    echo "$IMAGE_TAG" > .deployed-image-tag
    echo
    echo "Deployed. https://${domain}"
    echo "  staff:  https://${domain}/staff/login"
    echo "  widget: https://${domain}/widget"
    exit 0
  fi
  sleep 5
done

echo >&2
echo "error: the site did not answer /health within 150s." >&2
echo "  A brand-new certificate can take a minute; check the logs:" >&2
echo "    $COMPOSE logs --tail 50 traefik backend" >&2
exit 1
