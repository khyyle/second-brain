## macOS release checks
.PHONY: package-check release-sources update-test

package-check: ## Rebuild and test the app and Sparkle update ZIP
	$(MAKE) package
	$(MAKE) package-test
	$(MAKE) update-zip

release-sources: ## Fetch and verify sources after make package-check
	build/macos/venv/bin/python -I packaging/macos/third_party_sources.py

update-test: ## Rehearse an update from dist/ with a disposable vault
	@test -x build/macos/venv/bin/python && test -d 'dist/Second Brain.app' || $(MAKE) package
	build/macos/venv/bin/python -BEs packaging/macos/try_update.py

## Individual packaging steps
.PHONY: package package-test update-zip

package: ## Build the Apple Silicon app in dist/ (no installation)
	./packaging/macos/build.sh

package-test: ## Test the relocated app with an empty model cache
	build/macos/venv/bin/python -I packaging/macos/check_bundle.py

update-zip: ## Archive the existing app and verify the extracted copy
	build/macos/venv/bin/python -I packaging/macos/sparkle_release.py archive

## Versioning
.PHONY: prepare-release

prepare-release: ## VERSION=X.Y.Z  Update version, Mac build and uv.lock
ifneq ($(origin VERSION),command line)
	$(error Usage: make prepare-release VERSION=X.Y.Z)
endif
	uv run --directory . --project . --locked python packaging/macos/prepare_release.py "$$VERSION"
