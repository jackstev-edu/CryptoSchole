# CryptoSchole developer shortcuts. Paper trading only.
# On Windows without make, run the commands by hand or use the launcher.

.PHONY: dev backend frontend test test-backend test-frontend lint build up down logs e2e screenshots icon live-test

dev: ## hot-reload backend (8787) + frontend (5173, proxies /api and /ws)
	@echo "Backend http://localhost:8787  ·  Frontend http://localhost:5173"
	@(cd backend && uv run uvicorn cryptoschole.main:create_app --factory --reload --port 8787) & \
	 (cd frontend && npm install --no-audit --no-fund && npm run dev) ; wait

backend:
	cd backend && uv run python -m cryptoschole.main

frontend:
	cd frontend && npm run dev

test: test-backend test-frontend

test-backend:
	cd backend && uv run ruff check . && uv run pytest

test-frontend:
	cd frontend && npm run lint && npm run typecheck && npm test

live-test: ## opt-in: hits real public endpoints
	cd backend && uv run pytest -m live_public

build:
	docker compose build

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f --tail 100

e2e: ## Playwright smoke tests against a running app on :8787
	cd frontend && npx playwright test --project=smoke

screenshots: ## refresh docs/screenshots from a running app on :8787
	cd frontend && npx playwright test --project=screenshots

icon:
	python scripts/make_icon.py
