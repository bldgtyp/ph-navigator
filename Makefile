# ph-navigator-v2/Makefile
# All recipes are runnable standalone; this file is the discoverability
# layer for new contributors and LLM agents. Every recipe is
# `cd <subdir> && uv run …` or `cd <subdir> && pnpm …` so it never assumes
# the caller's working directory. See context/ENVIRONMENT.md.

.PHONY: help setup sync dev backend frontend agent-browser-ready agent-browser-check agent-shot agent-browser-cleanup typography-eval db db-up db-down db-wait db-reset db-reset-dev \
        object-store-up object-store-init object-store-down datasets-status datasets-apply datasets-publish-local \
        db-create-test db-migrate-test \
        migrate makemigration test test-backend test-frontend coverage typecheck check-static static-ruff static-architecture static-ty static-prettier static-eslint static-guards static-tsc \
        lint check ci ci-backend ci-frontend check-backend check-frontend frontend-dev-check build-frontend format format-check \
        backup-drill-local smoke seed-dev-user seed-agent-user seed-agent-browser seed-agent-mcp smoke-mcp-local seed-perf-stress seed-climate-bundle seed-dev-data seed-materials seed-glazing seed-frames seed-hbjson db-seed e2e e2e-perf e2e-report clean

# Local Postgres URL for the dedicated pytest database. Mirrors the dev
# URL in backend/.env.example with the database name swapped to *_test.
TEST_DATABASE_URL ?= postgresql://phn:phn_local_only@localhost:5433/ph_navigator_v2_test

# Local Postgres URLs for the dev database and its maintenance connection.
# The backup drill dumps the first and creates its scratch database via the
# second, so a port/password change lands in one place.
DEV_DATABASE_URL ?= postgresql://phn:phn_local_only@localhost:5433/ph_navigator_v2
ADMIN_DATABASE_URL ?= postgresql://phn:phn_local_only@localhost:5433/postgres

# pytest-xdist worker count. `auto` = one worker per available CPU. Each
# worker is routed to its own *_test_gw<N> database by tests/conftest.py;
# the worker database is created + migrated lazily on first use.
# Override locally with `PYTEST_WORKERS=0 make test-backend` to disable
# xdist (useful for `pdb`-style debugging of a single failing test).
PYTEST_WORKERS ?= auto

help: ## Show available recipes
	@awk 'BEGIN {FS = ":.*?## "} /^[a-zA-Z_-]+:.*?## / \
	{printf "  %-20s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ─────────────── setup ───────────────

# `setup` is also the one consistent provisioning command for a NEW git
# worktree: a fresh worktree has none of the gitignored deps/env files, and
# `setup` regenerates them. It additionally marks the regenerated dependency
# folders (backend/.venv, frontend/node_modules) as Dropbox-ignored, so a
# checkout under a Dropbox-backed path — including a worktree — never syncs
# them. The xattr step is guarded: a no-op when `xattr` is absent (non-macOS)
# or the path does not exist yet.
setup: ## First-time setup (Python, Node, env files, Dropbox-ignore)
	cd backend && uv python install 3.11 && uv sync
	cd frontend && pnpm install
	test -f backend/.env || cp backend/.env.example backend/.env
	test -f frontend/.env.local || cp frontend/.env.example frontend/.env.local
	@command -v xattr >/dev/null 2>&1 && { xattr -w com.dropbox.ignored 1 backend/.venv 2>/dev/null || true; xattr -w com.dropbox.ignored 1 frontend/node_modules 2>/dev/null || true; } || true

sync: ## Re-sync Python and Node deps from lockfiles
	cd backend && uv sync
	cd frontend && pnpm install --frozen-lockfile

# ─────────────── daily dev ───────────────

LOCAL_R2_ENDPOINT_URL ?= http://localhost:9000
LOCAL_R2_ACCESS_KEY_ID ?= phn_minio
LOCAL_R2_SECRET_ACCESS_KEY ?= phn_minio_local_only
LOCAL_R2_BUCKET ?= ph-navigator-v2-dev
PHN_DATA_DIR ?= $(abspath ../ph-navigator-data)

dev: db-up object-store-up object-store-init ## Start local services + remind user how to launch backend + frontend
	@echo ""
	@echo "Postgres and local object storage are up. In separate terminals, run:"
	@echo "  make backend   # FastAPI dev server on http://localhost:8000"
	@echo "  make frontend  # Vite dev server  on http://localhost:5173"
	@echo ""

backend: ## Run FastAPI dev server
	cd backend && \
	R2_ENDPOINT_URL="$${R2_ENDPOINT_URL:-$(LOCAL_R2_ENDPOINT_URL)}" \
	R2_ACCESS_KEY_ID="$${R2_ACCESS_KEY_ID:-$(LOCAL_R2_ACCESS_KEY_ID)}" \
	R2_SECRET_ACCESS_KEY="$${R2_SECRET_ACCESS_KEY:-$(LOCAL_R2_SECRET_ACCESS_KEY)}" \
	R2_BUCKET="$${R2_BUCKET:-$(LOCAL_R2_BUCKET)}" \
	uv run uvicorn main:app --reload --port 8000; \
	exit_code=$$?; \
	if [ $$exit_code -eq 130 ]; then \
		exit 0; \
	fi; \
	exit $$exit_code

frontend: ## Run Vite dev server
	cd frontend && pnpm exec vite --host 127.0.0.1 --port 5173 --strictPort; \
	exit_code=$$?; \
	if [ $$exit_code -eq 130 ]; then \
		exit 0; \
	fi; \
	exit $$exit_code

agent-browser-ready: ## Provision/check browser stack + isolated agent fixture
	cd backend && \
	LOCAL_R2_ENDPOINT_URL="$(LOCAL_R2_ENDPOINT_URL)" \
	LOCAL_R2_ACCESS_KEY_ID="$(LOCAL_R2_ACCESS_KEY_ID)" \
	LOCAL_R2_SECRET_ACCESS_KEY="$(LOCAL_R2_SECRET_ACCESS_KEY)" \
	LOCAL_R2_BUCKET="$(LOCAL_R2_BUCKET)" \
	uv run python -m scripts.ensure_agent_browser

agent-browser-check: ## Verify the browser stack without starting services
	cd backend && uv run python -m scripts.ensure_agent_browser --check

agent-shot: ## Screenshot a route with the self-cleaning Playwright helper. Args: ROUTE=/path [OUT=file] [EMAIL=..] [ARGS="--click .. --settle .."]
	cd frontend && node scripts/agent-browser.mjs "$(ROUTE)" $(if $(OUT),--out "$(OUT)",) $(if $(EMAIL),--email "$(EMAIL)",) $(ARGS)

agent-browser-cleanup: ## Reap orphaned MCP browser tooling + stale profiles (never touches real browsers)
	cd frontend && node scripts/agent-browser-cleanup.mjs $(if $(DRY),--dry-run,)

typography-eval: agent-browser-ready ## Rendered typography sweep + contract evaluator (see frontend/scripts/typography-rendered-contract.json)
	# The state manifest's record-modal state expands a Materials catalog row,
	# so the (global) catalog must be non-empty (it is empty on a fresh CI DB).
	# The idempotent seed inserts missing rows without updating existing rows.
	# Scoped to the agent user so it never rewrites the ed@example.com dev login.
	cd backend && uv run python -m scripts.seed_materials_catalog --email codex@example.com --display-name "Codex Agent"
	cd frontend && node scripts/font-audit-sweep.mjs
	cd frontend && node scripts/font-audit-eval.mjs

# ─────────────── database ───────────────

db-up: ## Start Postgres container
	docker compose up -d db

db-down: ## Stop Postgres container
	docker compose stop db

db: db-up ## Alias for db-up

db-wait: db-up ## Wait until local Postgres is accepting connections
	@until docker exec phn-v2-postgres pg_isready -U phn -d ph_navigator_v2 >/dev/null 2>&1; do \
		sleep 1; \
	done

object-store-up: ## Start local S3-compatible object storage for attachments
	docker compose up -d object-store

object-store-init: object-store-up ## Create the local attachment bucket + browser CORS policy
	cd backend && \
	R2_ENDPOINT_URL="$(LOCAL_R2_ENDPOINT_URL)" \
	R2_ACCESS_KEY_ID="$(LOCAL_R2_ACCESS_KEY_ID)" \
	R2_SECRET_ACCESS_KEY="$(LOCAL_R2_SECRET_ACCESS_KEY)" \
	R2_BUCKET="$(LOCAL_R2_BUCKET)" \
	uv run python -m scripts.init_object_store

object-store-down: ## Stop local object storage
	docker compose stop object-store

datasets-status: db-wait object-store-init migrate ## Compare licensed dataset published/applied/loaded versions
	cd backend && \
	R2_ENDPOINT_URL="$(LOCAL_R2_ENDPOINT_URL)" \
	R2_ACCESS_KEY_ID="$(LOCAL_R2_ACCESS_KEY_ID)" \
	R2_SECRET_ACCESS_KEY="$(LOCAL_R2_SECRET_ACCESS_KEY)" \
	R2_BUCKET="$(LOCAL_R2_BUCKET)" \
	uv run python -m scripts.datasets_status

datasets-apply: db-wait object-store-init migrate ## Apply db-seed datasets (ARGS="--slug x" or "--all-pending")
	cd backend && \
	R2_ENDPOINT_URL="$(LOCAL_R2_ENDPOINT_URL)" \
	R2_ACCESS_KEY_ID="$(LOCAL_R2_ACCESS_KEY_ID)" \
	R2_SECRET_ACCESS_KEY="$(LOCAL_R2_SECRET_ACCESS_KEY)" \
	R2_BUCKET="$(LOCAL_R2_BUCKET)" \
	uv run python -m scripts.datasets_apply $(ARGS)

datasets-publish-local: object-store-init ## Publish the private data checkout to local MinIO
	cd "$(PHN_DATA_DIR)" && \
	R2_ENDPOINT_URL="$(LOCAL_R2_ENDPOINT_URL)" \
	R2_ACCESS_KEY_ID="$(LOCAL_R2_ACCESS_KEY_ID)" \
	R2_SECRET_ACCESS_KEY="$(LOCAL_R2_SECRET_ACCESS_KEY)" \
	R2_BUCKET="$(LOCAL_R2_BUCKET)" \
	uv run --with boto3 --with jsonschema python tools/publish.py --publish --target local

db-reset: ## Destroy and recreate the Postgres volume (DANGER — wipes BOTH dev and test DBs)
	docker compose stop db
	docker compose rm -f db
	docker volume rm ph-navigator-v2_phn_v2_postgres_data 2>/dev/null || true
	docker compose up -d db

db-reset-dev: db-reset db-wait migrate db-seed ## Recreate local Postgres, migrate, and seed starter dev data

db-create-test: db-up ## Create the ph_navigator_v2_test database if missing (idempotent)
	@docker exec phn-v2-postgres sh -c '\
		psql -U phn -d ph_navigator_v2 -tAc \
		  "SELECT 1 FROM pg_database WHERE datname = '"'"'ph_navigator_v2_test'"'"'" \
		| grep -q 1 \
		|| psql -U phn -d ph_navigator_v2 -v ON_ERROR_STOP=1 -c \
		     "CREATE DATABASE ph_navigator_v2_test OWNER phn"'

db-migrate-test: db-create-test ## Apply Alembic migrations to the test database
	cd backend && DATABASE_URL="$(TEST_DATABASE_URL)" uv run alembic upgrade head

migrate: ## Apply Alembic migrations to head (dev database)
	cd backend && uv run alembic upgrade head

makemigration: ## Generate new empty Alembic migration ('make makemigration name=add_foo')
	cd backend && uv run alembic revision -m "$(name)"

# ─────────────── tests + quality ───────────────

test: test-backend test-frontend ## Run all unit / integration tests

test-backend: db-migrate-test ## Run backend tests against the dedicated *_test DB
	cd backend && DATABASE_URL="$(TEST_DATABASE_URL)" uv run pytest -n $(PYTEST_WORKERS)

coverage: db-migrate-test ## Run backend tests with coverage report (slower; opt-in)
	cd backend && DATABASE_URL="$(TEST_DATABASE_URL)" uv run pytest -n $(PYTEST_WORKERS) --cov=features --cov-report=term-missing

test-frontend:
	cd frontend && pnpm test

typecheck: ## Run backend static type checker
	cd backend && uv run ty check

check: ci ## Alias for the full local CI parity gate

ci: ci-backend ci-frontend ## Run the GitHub Actions CI jobs locally

ci-backend: db-wait db-create-test ## Run the backend GitHub Actions job locally
	cd backend && uv python install 3.11
	cd backend && uv sync --locked
	cd backend && uv run ruff format --check .
	cd backend && uv run ruff check .
	cd backend && uv run python -m scripts.check_backend_boundaries
	cd backend && uv run python -m scripts.check_agent_docs
	cd backend && uv run ty check
	cd backend && DATABASE_URL="$(TEST_DATABASE_URL)" uv run alembic upgrade head
	cd backend && DATABASE_URL="$(TEST_DATABASE_URL)" uv run pytest -n $(PYTEST_WORKERS)

ci-frontend: ## Run the frontend GitHub Actions job locally
	cd frontend && pnpm install --frozen-lockfile
	cd frontend && pnpm run format:check
	cd frontend && pnpm run lint
	cd frontend && pnpm run check:all
	cd frontend && pnpm test
	cd frontend && pnpm run build

check-backend: ci-backend ## Alias for backend CI parity checks

e2e: ## Run Playwright end-to-end tests (frontend must be running)
	cd frontend && pnpm run test:e2e

e2e-perf: ## Run opt-in frontend perf matrix (set PERF_PROJECT_ID; frontend/backend must be running)
	test -n "$(PERF_PROJECT_ID)" || { echo "PERF_PROJECT_ID is required. Run make seed-perf-stress first."; exit 1; }
	cd frontend && PHN_PERF=1 PERF_PROJECT_ID="$(PERF_PROJECT_ID)" E2E_EMAIL="$${E2E_EMAIL:-codex@example.com}" E2E_PASSWORD="$${E2E_PASSWORD:-password}" pnpm run test:e2e -- tests/e2e/perf

e2e-report: ## Open the last Playwright HTML report
	cd frontend && pnpm exec playwright show-report

STATIC_CHECKS = static-ruff static-architecture static-ty static-prettier static-eslint static-guards static-tsc

check-static: ## Every lint, type, architecture and docs check, in parallel; no DB, no tests
	@$(MAKE) --no-print-directory -j4 -k $(STATIC_CHECKS)

static-ruff:
	@cd backend && uv run ruff format --check . && uv run ruff check .

static-architecture:
	@cd backend && uv run python -m scripts.check_backend_boundaries
	@cd backend && uv run python -m scripts.check_agent_docs

static-ty:
	@cd backend && uv run ty check

static-prettier:
	@cd frontend && pnpm --silent run format:check --cache

static-eslint:
	@cd frontend && pnpm exec eslint --quiet --cache --cache-location node_modules/.cache/eslint/ .

static-guards:
	@cd frontend && pnpm --silent run check:all

static-tsc:
	@cd frontend && pnpm exec tsc -b

lint: ## Run linters (ruff + eslint)
	cd backend && uv run ruff check .
	cd frontend && pnpm run lint

check-frontend: ci-frontend ## Alias for frontend CI parity checks

frontend-dev-check: ## Fast frontend-only dev gate: format, lint, guards, build; no DB or Vitest
	cd frontend && pnpm run format:check
	cd frontend && pnpm run lint
	cd frontend && pnpm run check:all
	cd frontend && pnpm run build

build-frontend: ## Build the frontend production bundle
	cd frontend && pnpm run build

format: ## Auto-format code
	cd backend && uv run ruff format .
	cd frontend && pnpm run format

format-check: ## Check backend and frontend formatting without writing files
	cd backend && uv run ruff format --check .
	cd frontend && pnpm run format:check

# ─────────────── misc ───────────────

backup-drill-local: db-wait ## Round-trip the backup scripts against local Postgres (no prod, no real key)
	PHN_DRILL_SOURCE_URL="$(DEV_DATABASE_URL)" \
	PHN_DRILL_ADMIN_URL="$(ADMIN_DATABASE_URL)" \
	ops/backup/drill-local.sh

smoke: db-up ## Verify the box is wired up (run after `make setup`)
	cd backend && uv run python -c "import fastapi, psycopg, pydantic; print('backend ok')"
	cd backend && uv run python -m scripts.check_db
	cd frontend && node -e "console.log('frontend ok')"
	docker compose ps db

seed-dev-user: migrate ## Create/reset the default local editor login
	cd backend && uv run python -m scripts.seed_user --email ed@example.com --display-name "Ed May" --password "password"

seed-agent-user: migrate ## Create/reset the dedicated local Codex/agent editor login
	cd backend && uv run python -m scripts.seed_user --email codex@example.com --display-name "Codex Agent" --password "password"

seed-agent-browser: migrate ## Create/repair the Codex browser-test project and dirty draft; prints the test URL
	cd backend && uv run python -m scripts.seed_agent_browser_fixture

seed-agent-mcp: migrate ## Create/repair the local agent project and issue a full-scope PHN MCP token
	cd backend && uv run python -m scripts.issue_agent_mcp_token

smoke-mcp-local: ## Smoke local MCP tool discovery + read using PHN_MCP_TOKEN (backend must be running)
	@test -n "$$PHN_MCP_TOKEN" || { echo "Set PHN_MCP_TOKEN first, e.g. from make seed-agent-mcp"; exit 1; }
	cd backend && uv run python -m scripts.smoke_mcp_read --token "$$PHN_MCP_TOKEN"

seed-perf-stress: migrate ## Create/repair the Codex-owned frontend perf stress project; prints PERF_PROJECT_ID
	cd backend && uv run python -m scripts.seed_perf_stress_fixture

seed-climate-bundle: object-store-init ## Build the Phius + PHI climate bundles from local source + upload to MinIO (needs MinIO)
	cd backend && \
	R2_ENDPOINT_URL="$(LOCAL_R2_ENDPOINT_URL)" \
	R2_ACCESS_KEY_ID="$(LOCAL_R2_ACCESS_KEY_ID)" \
	R2_SECRET_ACCESS_KEY="$(LOCAL_R2_SECRET_ACCESS_KEY)" \
	R2_BUCKET="$(LOCAL_R2_BUCKET)" \
	uv run python -m scripts.seed_climate_bundle

seed-dev-data: migrate seed-climate-bundle ## Reset app rows; seed the default user, starter project, and climate (pulled from MinIO)
	cd backend && \
	R2_ENDPOINT_URL="$(LOCAL_R2_ENDPOINT_URL)" \
	R2_ACCESS_KEY_ID="$(LOCAL_R2_ACCESS_KEY_ID)" \
	R2_SECRET_ACCESS_KEY="$(LOCAL_R2_SECRET_ACCESS_KEY)" \
	R2_BUCKET="$(LOCAL_R2_BUCKET)" \
	uv run python -m scripts.seed_dev_db --reset

seed-materials: migrate ## Idempotently insert missing canonical Materials rows (408 rows)
	cd backend && uv run python -m scripts.seed_materials_catalog

seed-glazing: migrate ## Idempotently insert missing canonical Window-Glazing rows (41 rows)
	cd backend && uv run python -m scripts.seed_glazing_catalog

seed-frames: migrate ## Idempotently insert missing canonical Window-Frame rows (189 rows)
	cd backend && uv run python -m scripts.seed_frame_catalog

seed-hbjson: migrate object-store-init ## Seed the example HBJSON model into the starter project (needs MinIO)
	cd backend && \
	R2_ENDPOINT_URL="$(LOCAL_R2_ENDPOINT_URL)" \
	R2_ACCESS_KEY_ID="$(LOCAL_R2_ACCESS_KEY_ID)" \
	R2_SECRET_ACCESS_KEY="$(LOCAL_R2_SECRET_ACCESS_KEY)" \
	R2_BUCKET="$(LOCAL_R2_BUCKET)" \
	uv run python -m scripts.seed_hbjson_model

db-seed: seed-dev-data seed-materials seed-glazing seed-frames seed-hbjson ## Wipe app tables + seed user, starter project, catalogs, climate, and the example model from backend/seeds/
	@echo ""
	@echo "Local dev DB seeded from backend/seeds/."

clean: ## Remove caches and build artifacts (does NOT touch .venv or node_modules)
	find . -type d -name __pycache__ -exec rm -rf {} +
	find . -type d -name .pytest_cache -exec rm -rf {} +
	find . -type d -name .ruff_cache -exec rm -rf {} +
	rm -rf backend/_coverage_html backend/.coverage
	rm -rf frontend/dist frontend/build frontend/.vite
	rm -rf .playwright-mcp playwright-report test-results
