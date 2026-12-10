# On the server, before the first deploy: checks Docker, ports, RAM, disk,
# DNS and .env.prod, and says how to fix each failure. Changes nothing.
deploy-check:
	./infra/scripts/deploy-check.sh

# --- on the server: the same jobs, against the PRODUCTION stack ----------
# The targets above (seed-admin, seed-demo, migrate...) use the development
# compose file. On the server, use these.
# IMAGE_TAG is the images deploy.sh last started, so one-off jobs run the
# same code as the site. Before the first deploy, the checkout's own commit.
PROD_TAG = $(shell cat .deployed-image-tag 2>/dev/null || echo sha-$$(git rev-parse HEAD))
PROD = IMAGE_TAG=$(PROD_TAG) docker compose -f infra/docker/docker-compose.prod.yml --env-file .env.prod

# A login. Hotel staff:  make prod-admin EMAIL=frontdesk@thehotel.com HOTEL=1
# You, across every hotel:  make prod-admin EMAIL=you@yourdomain.com HOTEL=0 ROLE=platform_admin
# The password is printed ONCE.
prod-admin:
	$(PROD) run --rm backend python -m app.scripts.seed_admin --email $(EMAIL) --hotel-id $(HOTEL) --role $(or $(ROLE),admin) $(ARGS)

# The fictional demo hotel, for sales demos.
prod-seed-demo:
	$(PROD) run --rm backend python -m app.scripts.seed_demo $(ARGS)

# WhatsApp: the same jobs as channels-retry / whatsapp-number, in production.
prod-channels-retry:
	$(PROD) run --rm backend python -m app.scripts.channels_retry

prod-conversations-expire:
	$(PROD) run --rm backend python -m app.scripts.conversations_expire

prod-transcripts-purge:
	$(PROD) run --rm backend python -m app.scripts.transcripts_purge

prod-whatsapp-number:
	$(PROD) run --rm backend python -m app.scripts.whatsapp_number --hotel-id $(HOTEL) --number-id "$(NUMBER_ID)"

prod-logs:
	$(PROD) logs -f --tail 100 $(or $(SERVICE),backend)

prod-status:
	$(PROD) ps

# After a deploy, from anywhere: checks the live site end to end.
#   make smoke-test URL=https://chat.yourhotel.com HOTEL=1
smoke-test:
	./infra/scripts/smoke-test.sh $(URL) $(HOTEL)

dev:
	@test -f .env || cp .env.example .env
	docker compose -f infra/docker/docker-compose.yml up --build

down:
	docker compose -f infra/docker/docker-compose.yml down

test:
	docker compose -f infra/docker/docker-compose.yml run --rm backend pytest

eval:
	docker compose -f infra/docker/docker-compose.yml run --rm backend pytest tests/llm_eval -s

# R5: the 30-case evaluation against the demo hotel. Prints refusal rate and
# hallucination count. Keyless unless RUN_HOSTED_CHAT_EVAL=1 is set.
eval-r5:
	docker compose -f infra/docker/docker-compose.yml run --rm -e RUN_HOSTED_CHAT_EVAL backend pytest tests/llm_eval/test_r5_eval.py -s -q -p no:cacheprovider

# Browser tests: the journeys a hotel depends on, through the real app,
# on a phone-sized guest page and a desktop staff page. Needs the stack up
# (`make dev` in another terminal). Uses its own hotel and login, reset each
# run, so it never touches the demo hotel. First time: make e2e-install
e2e:
	cd e2e && npx playwright test

e2e-install:
	cd e2e && npm ci && npx playwright install chromium

# The model path, which CI never runs: the same 128 cases as the eval gates,
# with the provider in .env, compared case by case with the last run. Saves
# to backend/eval-runs/model/. Exit 1 on any hallucination. About 400 model
# calls; run part of it with  make eval-model ARGS="--sets en"
eval-model:
	docker compose -f infra/docker/docker-compose.yml run --rm --no-deps -e GIT_COMMIT=$(shell git rev-parse --short HEAD) backend python -m tests.llm_eval.model_eval $(ARGS)

migrate:
	docker compose -f infra/docker/docker-compose.yml run --rm backend alembic upgrade head

revision:
	docker compose -f infra/docker/docker-compose.yml run --rm backend alembic revision --autogenerate -m "$(m)"

# Create/update a staff login. Prints a generated password once.
# Override: make seed-admin ARGS="--email me@hotel.com --hotel-id 2"
seed-admin:
	docker compose -f infra/docker/docker-compose.yml run --rm backend python -m app.scripts.seed_admin $(ARGS)

# Load the fictional demo property, Juniper House, or reset it to its known
# state. Keep an existing copy with: make seed-demo ARGS=--keep
seed-demo:
	docker compose -f infra/docker/docker-compose.yml run --rm backend python -m app.scripts.seed_demo $(ARGS)

# WhatsApp: answer stored guest messages that never got a reply, and resend
# replies that failed for a reason worth retrying. Safe any time.
channels-retry:
	docker compose -f infra/docker/docker-compose.yml run --rm backend python -m app.scripts.channels_retry

# Route a WhatsApp business number to a hotel (Meta's phone_number_id).
#   make whatsapp-number HOTEL=1 NUMBER_ID=123456789012345
conversations-expire:
	docker compose -f infra/docker/docker-compose.yml run --rm backend python -m app.scripts.conversations_expire

transcripts-purge:
	docker compose -f infra/docker/docker-compose.yml run --rm backend python -m app.scripts.transcripts_purge

whatsapp-number:
	docker compose -f infra/docker/docker-compose.yml run --rm backend python -m app.scripts.whatsapp_number --hotel-id $(HOTEL) --number-id "$(NUMBER_ID)"

# Print a fresh JWT_SECRET for .env. Touches no database.
jwt-secret:
	docker compose -f infra/docker/docker-compose.yml run --rm backend python -m app.scripts.seed_admin --print-secret
