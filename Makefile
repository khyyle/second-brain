.DEFAULT_GOAL := help

dev: ## Build the GUI and launch it with the local HTTP backend
	uv run python scripts/dev.py

prepare-release: ## Set VERSION=X.Y.Z, increment the Mac build and refresh uv.lock
ifneq ($(origin VERSION),command line)
	$(error Usage: make prepare-release VERSION=X.Y.Z)
endif
	uv run --directory . --project . --locked python packaging/macos/prepare_release.py "$$VERSION"

package-check: ## Rebuild and test the standalone app and disk image
	$(MAKE) package
	$(MAKE) package-test
	$(MAKE) dmg
	$(MAKE) dmg-test

release-sources: ## Fetch and verify matching third-party sources after package-check
	build/macos/venv/bin/python -I packaging/macos/third_party_sources.py

package: ## Build a standalone Apple Silicon app under dist/ without installing it
	./packaging/macos/build.sh

package-test: ## Move and exercise the app from make package with an empty model cache
	build/macos/venv/bin/python -I packaging/macos/check.py

dmg: ## Wrap the packaged app in a compressed disk image under dist/
	build/macos/venv/bin/python -I packaging/macos/dmg.py create

dmg-test: ## Mount the disk image and verify a disposable copy of the app
	build/macos/venv/bin/python -I packaging/macos/dmg.py verify

setup-pi: ## Set up the checkout environment and Node dependencies for LLM providers
	UV_PROJECT_ENVIRONMENT=.venv uv sync --locked --python 3.11
	./scripts/setup-pi.sh .venv/bin src/second_brain/cloud_llm/pi

pi-test: ## Test the Pi provider adapter after make setup-pi
	.venv/bin/node --test src/second_brain/cloud_llm/pi/tests/pi-helper.test.mjs

gui-smoke: ## Test the Swift HTTP client against a temporary real backend
	uv run pytest src/second_brain/django_config/tests/test_gui_http.py --run-gui-http -q

gui-test: ## Run Swift tests (requires Xcode, not only Command Line Tools)
	DEVELOPER_DIR="$${DEVELOPER_DIR:-/Applications/Xcode.app/Contents/Developer}" swift test --package-path gui/SecondBrainBar

backend: ## Prepare the vault and run the Django API (configuration from .env)
	uv run second-brain-backend

backend-check: ## Check Django configuration without starting the server
	uv run python manage.py check

backend-test: ## Run the backend app and HTTP tests
	uv run pytest src/second_brain/apps src/second_brain/django_config/tests

install-hooks: ## Install pre-commit and commit-msg git hooks (run once after cloning)
	uv run pre-commit install && uv run pre-commit install --hook-type commit-msg

test: ## Run the full test suite
	uv run pytest

lint: ## Run the ruff linter
	uv run ruff check .

format: ## Auto-format and fix lint issues with ruff
	uv run ruff format . && uv run ruff check --fix .

typecheck: ## Run mypy (opt-in; may be noisy until annotations are clean)
	uv run mypy src

check: lint test ## Run Python lint and tests

help: ## Show this help message
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

.PHONY: dev prepare-release package-check release-sources package package-test dmg dmg-test setup-pi pi-test gui-test gui-smoke backend backend-check backend-test install-hooks test lint format typecheck check help
