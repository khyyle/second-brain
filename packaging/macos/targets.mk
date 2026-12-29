## macOS release checks
.PHONY: package-check release-sources

package-check: ## Rebuild and test the standalone app and DMG
	$(MAKE) package
	$(MAKE) package-test
	$(MAKE) dmg
	$(MAKE) dmg-test

release-sources: ## Fetch and verify sources after make package-check
	build/macos/venv/bin/python -I packaging/macos/third_party_sources.py

## Individual packaging steps
.PHONY: package package-test dmg dmg-test

package: ## Build the Apple Silicon app in dist/ (no installation)
	./packaging/macos/build.sh

package-test: ## Test the relocated app with an empty model cache
	build/macos/venv/bin/python -I packaging/macos/check.py

dmg: ## Create a compressed disk image from the existing app
	build/macos/venv/bin/python -I packaging/macos/dmg.py create

dmg-test: ## Mount the DMG read-only and test a copy after ejecting
	build/macos/venv/bin/python -I packaging/macos/dmg.py verify

## Versioning
.PHONY: prepare-release

prepare-release: ## VERSION=X.Y.Z  Update version, Mac build and uv.lock
ifneq ($(origin VERSION),command line)
	$(error Usage: make prepare-release VERSION=X.Y.Z)
endif
	uv run --directory . --project . --locked python packaging/macos/prepare_release.py "$$VERSION"
