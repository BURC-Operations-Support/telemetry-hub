.DEFAULT_GOAL := help

.PHONY: help init-env setup test lint format check reset-environment verify-build ci verify-runtime test-postgres

RUNTIME_IMAGE ?= telemetryhub:local
PLATFORM ?=

help: ## Discovery | Show available developer commands
	@printf '%s\n\n' 'Telemetry Hub — Boston University Robotics Club (BURC)'
	@awk 'BEGIN {FS = "[:|]"} /^[a-z-]+:.*## .* \| / { \
		group = $$2; sub(/^.*## /, "", group); sub(/ $$/, "", group); \
		if (group != previous) {printf "\n%s\n", group; previous = group} \
		sub(/^ /, "", $$3); printf "  %-20s %s\n", $$1, $$3 \
	}' $(MAKEFILE_LIST)

init-env: ## Environment | Create .env from the example if absent
	@if [ ! -f .env ]; then cp .env.example .env && printf '%s\n' 'Created .env from .env.example'; fi

# Limit cleanup to this project's services that were not already running.
define compose_checks
	@set -eu; \
	running=$$(docker compose ps --status running --services); \
	stop_services=""; \
	for service in dev postgres; do \
		if ! printf '%s\n' "$$running" | grep -Fxq "$$service"; then \
			stop_services="$$stop_services $$service"; \
		fi; \
	done; \
	trap 'status=$$?; if [ -n "$$stop_services" ]; then docker compose stop $$stop_services || { cleanup_status=$$?; [ "$$status" -ne 0 ] || status=$$cleanup_status; }; fi; exit "$$status"' EXIT; \
	trap 'exit 130' INT; trap 'exit 143' TERM; \
	docker compose up -d $(build_option) --wait dev; \
	docker compose exec -T dev uv sync --locked; \
	$(1)
endef

dev = docker compose exec -T dev
probe_db = $(dev) uv run python scripts/verify_postgres_adapter.py
pytest = $(dev) uv run pytest
ruff_lint = $(dev) uv run ruff check .
ruff_format_check = $(dev) uv run ruff format --check .
pyright = $(dev) uv run pyright

setup reset-environment ci: build_option = --build

setup: init-env ## Environment | Build and verify the development environment
	$(call compose_checks,$(probe_db); $(ruff_lint); $(pyright))

reset-environment: init-env ## Environment | Rebuild and recheck development while keeping database data
	$(call compose_checks,$(probe_db); $(ruff_format_check); $(pytest); $(ruff_lint); $(pyright))

test: init-env ## Quality | Run the Python tests
	$(call compose_checks,$(pytest))

test-postgres: ## Quality | Run PostgreSQL integration tests against a disposable database
	@bash scripts/test-postgres.sh

lint: init-env ## Quality | Check Python lint rules
	$(call compose_checks,$(ruff_lint))

format: init-env ## Quality | Rewrite Python files with Ruff
	$(call compose_checks,$(dev) uv run ruff format .)

check: init-env ## Quality | Check formatting, lint, types, and tests
	$(call compose_checks,$(ruff_format_check); $(ruff_lint); $(pyright); $(pytest))

# Test the wheel in a fresh venv outside the checkout before copying dist outputs.
package_check = $(dev) sh -eu -c '\
	work=$$(mktemp -d); trap '\''rm -rf -- "$$work"'\'' EXIT; \
	uv build --out-dir "$$work/dist"; \
	uv venv "$$work/venv"; \
	uv pip install --python "$$work/venv/bin/python" "$$work"/dist/*.whl; \
	cd "$$work"; \
	"$$work/venv/bin/python" -c "import telemetryhub"; \
	"$$work/venv/bin/telemetryhub"; \
	mkdir -p /workspace/dist; \
	cp "$$work"/dist/*.whl "$$work"/dist/*.tar.gz /workspace/dist/'

verify-build: init-env ## Delivery | Build distributions and smoke-test the installed wheel
	$(call compose_checks,$(package_check))

ci: init-env ## Delivery | Run CI quality gates and verify Python distributions
	$(call compose_checks,$(probe_db); $(pytest); $(ruff_lint); $(pyright); $(ruff_format_check); $(package_check))

verify-runtime: ## Delivery | Build and smoke-test the runtime image locally
	docker buildx build --load --target runtime $(if $(PLATFORM),--platform $(PLATFORM)) --tag "$(RUNTIME_IMAGE)" .
	docker run --rm --network none $(if $(PLATFORM),--platform $(PLATFORM)) "$(RUNTIME_IMAGE)"
