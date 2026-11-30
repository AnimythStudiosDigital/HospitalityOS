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

# Print a fresh JWT_SECRET for .env. Touches no database.
jwt-secret:
	docker compose -f infra/docker/docker-compose.yml run --rm backend python -m app.scripts.seed_admin --print-secret
