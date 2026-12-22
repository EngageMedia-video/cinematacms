.PHONY: docker-up docker-down docker-restart docker-logs docker-ps docker-clean docker-build docker-shell-db docker-shell-redis test-db-up test-db-stop sync help dev-server start-celery-beat stop-celery-beat start-celery-long stop-celery-long start-celery-short stop-celery-short start-celery-whisper stop-celery-whisper celery-beat-start celery-beat-stop celery-beat-restart celery-long-start celery-long-stop celery-long-restart celery-short-start celery-short-stop celery-short-restart celery-whisper-start celery-whisper-stop celery-whisper-restart celery-start-all celery-stop-all celery-restart-all celery-status frontend-build frontend-dev storybook storybook-build storybook-test design-system frontend-clean quick-build test lint typecheck agent-check test-ci openapi-schema

# Docker compose file to use
COMPOSE_FILE = docker-compose.dev.yml

# Makefile for CinemataCMS Celery Services

# Common variables
APP_DIR := .
CELERY_BIN := uv run celery
CELERY_APP := cms
CELERYD_LOG_LEVEL := INFO
CELERYD_PID_DIR := $(APP_DIR)/pids
CELERYD_LOG_DIR := $(APP_DIR)/logs
TEST_SETTINGS ?= cms.test_settings
TEST_ARGS ?=
TEST_DATABASE_PORT ?= 5433
BASE_REF ?= origin/main

# Ensure directories exist
$(shell mkdir -p $(CELERYD_PID_DIR) $(CELERYD_LOG_DIR))

CELERYD_PID_FILE := $(CELERYD_PID_DIR)/%n.pid
CELERYD_LOG_FILE := $(CELERYD_LOG_DIR)/%N.log

## BEAT Service
BEAT_PID_FILE := $(CELERYD_PID_DIR)/beat.pid
BEAT_LOG_FILE := $(CELERYD_LOG_DIR)/beat.log

help:
	@echo "Cinemata CMS - Docker Development Commands"
	@echo ""
	@echo "Usage:"
	@echo "  make docker-up        - Start all services"
	@echo "  make docker-down      - Stop all services"
	@echo "  make docker-restart   - Restart all services"
	@echo "  make docker-logs      - View logs from all services"
	@echo "  make docker-ps        - List running services"
	@echo "  make docker-clean     - Remove volumes and containers"
	@echo "  make docker-build     - Build or rebuild services"
	@echo "  make docker-shell-db  - Open a shell in the database container"
	@echo "  make docker-shell-redis - Open a shell in the redis container"
	@echo "  make test-db-up       - Start the disposable PostgreSQL test fixture"
	@echo "  make test-db-stop     - Stop the PostgreSQL test fixture"
	@echo "  make sync          - Sync Python dependencies using uv"
	@echo "  make dev-server    - Start the development server"
	@echo ""
	@echo "Frontend Commands:"
	@echo "  make frontend-build  - Build all frontend packages and collect static"
	@echo "  make frontend-dev    - Start frontend development server"
	@echo "  make storybook - Start Storybook for shared components"
	@echo "  make storybook-build - Build static Storybook output"
	@echo "  make storybook-test - Run shared component tests"
	@echo "  make design-system   - Build the Cinemata design-system export into frontend/build/design-system"
	@echo "  make frontend-clean  - Clean frontend build directories"
	@echo "  make quick-build     - Quick frontend build (main app only)"
	@echo ""
	@echo "Quality & Tests:"
	@echo "  make test            - Run Django test suite (verbose)"
	@echo "  make lint            - Run pre-commit on all files"
	@echo "  make typecheck       - Run basedpyright against .basedpyright/baseline.json"
	@echo "  make agent-check     - Run the shared baseline verification"
	@echo "  make test-ci         - Run tests with --keepdb --parallel (CI mode)"
	@echo "  make openapi-schema  - Regenerate config/contracts/openapi.yaml from the DRF views"
	@echo ""
	@echo "Celery Commands:"
	@echo "  make celery-beat-start    - Start Celery beat scheduler"
	@echo "  make celery-beat-stop     - Stop Celery beat scheduler"
	@echo "  make celery-long-start    - Start long tasks worker"
	@echo "  make celery-long-stop     - Stop long tasks worker"
	@echo "  make celery-short-start   - Start short tasks workers"
	@echo "  make celery-short-stop    - Stop short tasks workers"
	@echo "  make celery-whisper-start - Start whisper tasks worker"
	@echo "  make celery-whisper-stop  - Stop whisper tasks worker"
	@echo "  make celery-start-all     - Start all Celery services"
	@echo "  make celery-stop-all      - Stop all Celery services"
	@echo "  make celery-status        - Show Celery process status"

docker-up:
	docker compose -f $(COMPOSE_FILE) up -d

docker-down:
	docker compose -f $(COMPOSE_FILE) down

docker-restart:
	docker compose -f $(COMPOSE_FILE) restart

docker-logs:
	docker compose -f $(COMPOSE_FILE) logs -f

docker-ps:
	docker compose -f $(COMPOSE_FILE) ps

docker-clean:
	docker compose -f $(COMPOSE_FILE) down -v --remove-orphans

docker-build:
	docker compose -f $(COMPOSE_FILE) build

docker-shell-db:
	docker compose -f $(COMPOSE_FILE) exec db sh

docker-shell-redis:
	docker compose -f $(COMPOSE_FILE) exec redis sh

test-db-up:
	docker compose -f $(COMPOSE_FILE) --profile test up -d --wait test-db

test-db-stop:
	docker compose -f $(COMPOSE_FILE) --profile test stop test-db

sync:
	@echo "Syncing Python dependencies using uv..."
	uv sync

dev-server:
	uv run manage.py runserver

## BEAT Service
celery-beat-start:
	$(CELERY_BIN) -A $(CELERY_APP) beat \
		--pidfile=$(BEAT_PID_FILE) \
		--logfile=$(BEAT_LOG_FILE) \
		--loglevel=$(CELERYD_LOG_LEVEL) \

celery-beat-stop:
	@if [ -f $(BEAT_PID_FILE) ]; then \
		kill -TERM $$(cat $(BEAT_PID_FILE)) || true; \
		rm -f $(BEAT_PID_FILE); \
	else \
		echo "Beat PID file not found"; \
	fi

celery-beat-restart: celery-beat-stop celery-beat-start

## LONG Tasks Worker
LONG_NODES := long1
LONG_QUEUE := long_tasks
LONG_OPTS := -Ofair --prefetch-multiplier=1

celery-long-start:
	$(CELERY_BIN) -A $(CELERY_APP) worker \
		-n long1@%h \
		--pidfile=$(CELERYD_PID_DIR)/long.pid \
		--logfile=$(CELERYD_LOG_DIR)/long.log \
		--loglevel=$(CELERYD_LOG_LEVEL) \
		$(LONG_OPTS) \
		-Q $(LONG_QUEUE) \

celery-long-stop:
	@if [ -f $(CELERYD_PID_DIR)/long.pid ]; then \
		kill -TERM $$(cat $(CELERYD_PID_DIR)/long.pid) || true; \
		rm -f $(CELERYD_PID_DIR)/long.pid; \
	else \
		echo "Long worker PID file not found"; \
	fi

celery-long-restart: celery-long-stop celery-long-start

## SHORT Tasks Worker
SHORT_NODES := short1 short2
SHORT_QUEUE := short_tasks
SHORT_OPTS := --soft-time-limit=300 --concurrency=10

celery-short-start:
	$(CELERY_BIN) -A $(CELERY_APP) worker \
		-n short1@%h \
		--pidfile=$(CELERYD_PID_DIR)/short.pid \
		--logfile=$(CELERYD_LOG_DIR)/short.log \
		--loglevel=$(CELERYD_LOG_LEVEL) \
		$(SHORT_OPTS) \
		-Q $(SHORT_QUEUE) \

celery-short-stop:
	@if [ -f $(CELERYD_PID_DIR)/short.pid ]; then \
		kill -TERM $$(cat $(CELERYD_PID_DIR)/short.pid) || true; \
		rm -f $(CELERYD_PID_DIR)/short.pid; \
	else \
		echo "Short worker PID file not found"; \
	fi

celery-short-restart: celery-short-stop celery-short-start

## WHISPER Tasks Worker
WHISPER_NODES := whisper1
WHISPER_QUEUE := whisper_tasks
WHISPER_OPTS := -Ofair --prefetch-multiplier=1

celery-whisper-start:
	$(CELERY_BIN) -A $(CELERY_APP) worker \
		-n whisper1@%h \
		--pidfile=$(CELERYD_PID_DIR)/whisper.pid \
		--logfile=$(CELERYD_LOG_DIR)/whisper.log \
		--loglevel=$(CELERYD_LOG_LEVEL) \
		$(WHISPER_OPTS) \
		-Q $(WHISPER_QUEUE) \

celery-whisper-stop:
	@if [ -f $(CELERYD_PID_DIR)/whisper.pid ]; then \
		kill -TERM $$(cat $(CELERYD_PID_DIR)/whisper.pid) || true; \
		rm -f $(CELERYD_PID_DIR)/whisper.pid; \
	else \
		echo "Whisper worker PID file not found"; \
	fi

celery-whisper-restart: celery-whisper-stop celery-whisper-start

## EMAIL Tasks Worker
EMAIL_QUEUE := email_tasks
EMAIL_OPTS := --concurrency=4 --prefetch-multiplier=1

celery-email-start:
	$(CELERY_BIN) -A $(CELERY_APP) worker \
		-n email1@%h \
		--pidfile=$(CELERYD_PID_DIR)/email.pid \
		--logfile=$(CELERYD_LOG_DIR)/email.log \
		--loglevel=$(CELERYD_LOG_LEVEL) \
		$(EMAIL_OPTS) \
		-Q $(EMAIL_QUEUE) \

celery-email-stop:
	@if [ -f $(CELERYD_PID_DIR)/email.pid ]; then \
		kill -TERM $$(cat $(CELERYD_PID_DIR)/email.pid) || true; \
		rm -f $(CELERYD_PID_DIR)/email.pid; \
	else \
		echo "Email worker PID file not found"; \
	fi

celery-email-restart: celery-email-stop celery-email-start

## Combined Commands
celery-start-all:
	$(CELERY_BIN) -A $(CELERY_APP) beat \
		--pidfile=$(BEAT_PID_FILE) \
		--logfile=$(BEAT_LOG_FILE) \
		--loglevel=$(CELERYD_LOG_LEVEL) \
		--detach
	$(CELERY_BIN) -A $(CELERY_APP) worker \
		-n long1@%h \
		--pidfile=$(CELERYD_PID_DIR)/long.pid \
		--logfile=$(CELERYD_LOG_DIR)/long.log \
		--loglevel=$(CELERYD_LOG_LEVEL) \
		$(LONG_OPTS) \
		-Q $(LONG_QUEUE) \
		--detach
	$(CELERY_BIN) -A $(CELERY_APP) worker \
		-n short1@%h \
		--pidfile=$(CELERYD_PID_DIR)/short.pid \
		--logfile=$(CELERYD_LOG_DIR)/short.log \
		--loglevel=$(CELERYD_LOG_LEVEL) \
		$(SHORT_OPTS) \
		-Q $(SHORT_QUEUE) \
		--detach
	$(CELERY_BIN) -A $(CELERY_APP) worker \
		-n whisper1@%h \
		--pidfile=$(CELERYD_PID_DIR)/whisper.pid \
		--logfile=$(CELERYD_LOG_DIR)/whisper.log \
		--loglevel=$(CELERYD_LOG_LEVEL) \
		$(WHISPER_OPTS) \
		-Q $(WHISPER_QUEUE) \
		--detach
	$(CELERY_BIN) -A $(CELERY_APP) worker \
		-n email1@%h \
		--pidfile=$(CELERYD_PID_DIR)/email.pid \
		--logfile=$(CELERYD_LOG_DIR)/email.log \
		--loglevel=$(CELERYD_LOG_LEVEL) \
		$(EMAIL_OPTS) \
		-Q $(EMAIL_QUEUE) \
		--detach

celery-stop-all: celery-beat-stop celery-long-stop celery-short-stop celery-whisper-stop celery-email-stop

celery-restart-all: celery-stop-all celery-start-all

celery-status:
	ps aux | grep '[c]elery' || echo "No celery processes running"

## Frontend Build Commands
frontend-build:
	@echo "Building all frontend packages..."
	@bash ./scripts/build_frontend.sh

frontend-dev:
	@echo "Starting frontend development server..."
	cd frontend && pnpm run dev

storybook:
	@echo "Starting Storybook..."
	cd frontend && pnpm run storybook

storybook-build:
	@echo "Building Storybook..."
	cd frontend && pnpm run build-storybook

storybook-test:
	@echo "Running shared component tests..."
	cd frontend && pnpm run test:components

design-system:
	@echo "Building the design-system export..."
	cd frontend && pnpm run build:design-system
	uv run python -m scripts.build_design_system

frontend-clean:
	@echo "Cleaning frontend build directories..."
	rm -rf frontend/build/production
	rm -rf frontend/build/design-system
	rm -rf frontend/storybook-static
	rm -rf frontend/packages/vjs-plugin/dist
	rm -rf frontend/packages/vjs-plugin-font-icons/dist
	rm -rf frontend/packages/media-player/dist
	rm -rf static_collected
	@echo "Frontend build directories cleaned"

# Quick development build command
quick-build:
	@echo "Quick frontend build (main app only)..."
	cd frontend && pnpm run build
	python manage.py collectstatic --noinput
	@echo "Quick build complete!"

## Quality & Tests
test:
	@echo "Running Django test suite..."
	TEST_DATABASE_PORT=$(TEST_DATABASE_PORT) DJANGO_SETTINGS_MODULE=$(TEST_SETTINGS) uv run python manage.py test --verbosity=2 $(TEST_ARGS)

lint:
	@echo "Running pre-commit on all files..."
	uv run pre-commit run --all-files --show-diff-on-failure

typecheck:
	@echo "Running basedpyright against the baseline..."
	uv run --frozen basedpyright
	uv run python scripts/check_basedpyright_baseline.py $(BASE_REF)

agent-check:
	@echo "Checking the patch and repository-wide quality gates..."
	git diff --check
	git diff --cached --check
	uv run python scripts/check_untracked_files.py
	$(MAKE) lint
	$(MAKE) typecheck
	pnpm --dir frontend run lint:modern
	pnpm --dir frontend run lint:legacy
	pnpm --dir frontend run lint:static
	node .github/scripts/analytics-coverage.mjs
	node --test .github/scripts/analytics-coverage.test.mjs .github/scripts/analytics-declaration.test.mjs
	uv run python scripts/validate_observability_coverage.py

openapi-schema:
	SECRET_KEY=openapi-schema-only DJANGO_SETTINGS_MODULE=$(TEST_SETTINGS) uv run python manage.py spectacular --file config/contracts/openapi.yaml

test-ci:
	@echo "Running tests with --keepdb --parallel..."
	TEST_DATABASE_PORT=$(TEST_DATABASE_PORT) DJANGO_SETTINGS_MODULE=$(TEST_SETTINGS) uv run python manage.py test --keepdb --parallel --verbosity=2 $(TEST_ARGS)
