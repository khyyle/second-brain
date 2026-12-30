.DEFAULT_GOAL := help

# Resolve the include beside this file even when invoked with make -f from elsewhere.
root_makefile := $(lastword $(MAKEFILE_LIST))
release_makefile := $(dir $(root_makefile))packaging/macos/targets.mk
include $(release_makefile)

## Development
.PHONY: dev backend setup-pi install-hooks

dev: ## Launch the GUI with the local HTTP backend
	uv run python scripts/dev.py

backend: ## Start the Django API without the GUI
	uv run second-brain-backend

setup-pi: ## Set up Python and Node dependencies for Pi
	UV_PROJECT_ENVIRONMENT=.venv uv sync --locked --python 3.11
	./scripts/setup-pi.sh .venv/bin src/second_brain/cloud_llm/pi

install-hooks: ## Install Git hooks once per clone
	uv run pre-commit install && uv run pre-commit install --hook-type commit-msg

## Code quality
.PHONY: check test lint format typecheck

check: lint test ## Run Python lint and tests

test: ## Run the Python test suite
	uv run pytest

lint: ## Check Python code with Ruff
	uv run ruff check .

format: ## Format Python code and fix lint issues
	uv run ruff format . && uv run ruff check --fix .

typecheck: ## Run mypy over src (opt-in)
	uv run mypy src

## Component checks
.PHONY: backend-check backend-test gui-test gui-smoke pi-test

backend-check: ## Validate the Django configuration
	uv run python manage.py check

backend-test: ## Run backend app and HTTP tests
	uv run pytest src/second_brain/apps src/second_brain/django_config/tests

gui-test: ## Run Swift tests (requires Xcode)
	DEVELOPER_DIR="$${DEVELOPER_DIR:-/Applications/Xcode.app/Contents/Developer}" swift test --disable-keychain --disable-netrc --package-path gui/SecondBrainBar

gui-smoke: ## Test the GUI and backend together in a temporary vault
	uv run pytest src/second_brain/django_config/tests/test_gui_http.py --run-gui-http -q

pi-test: ## Test the Pi provider adapter after make setup-pi
	.venv/bin/node --test src/second_brain/cloud_llm/pi/tests/pi-helper.test.mjs

## Help
.PHONY: help help-release

help: $(root_makefile) ## Show development commands
help-release: $(release_makefile) ## Show macOS packaging and release commands

help help-release:
	@awk -F ':.*## ' '\
		/^## / { printf "%s%s\n", (section++ ? "\n" : ""), substr($$0, 4) } \
		/^[a-zA-Z_-]+:.*## / { printf "  make %-16s %s\n", $$1, $$2 } \
	' "$<"
