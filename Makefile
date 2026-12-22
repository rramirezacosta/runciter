APP_ID := io.github.rramirezacosta.runciter
ARCH ?= $(shell uname -m)
VERSION ?= $(shell sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -n 1)

# Python / dev tools (prefer local .venv when present)
VENV ?= .venv
PYTHON := $(if $(wildcard $(VENV)/bin/python),$(VENV)/bin/python,python3)
PYTEST := $(if $(wildcard $(VENV)/bin/pytest),$(VENV)/bin/pytest,pytest)
RUFF := $(if $(wildcard $(VENV)/bin/ruff),$(VENV)/bin/ruff,ruff)
MYPY := $(if $(wildcard $(VENV)/bin/mypy),$(VENV)/bin/mypy,mypy)

# Flatpak
DIST_DIR ?= dist
FLATPAK_MANIFEST := build-aux/flatpak/$(APP_ID).json
FLATPAK_BUILD_DIR ?= build/flatpak/build
FLATPAK_REPO_DIR ?= build/flatpak/repo
FLATPAK_STATE_DIR ?= .flatpak-builder
FLATPAK_BUNDLE := $(DIST_DIR)/runciter-$(VERSION)-$(ARCH).flatpak

.DEFAULT_GOAL := help

.PHONY: help test coverage lint format-check typecheck check release-check pot translations \
        flatpak flatpak-install flatpak-run flatpak-bundle flatpak-clean \
        clean

help: ## Show available targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  %-18s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

test: ## Run pytest test suite
	$(PYTEST) -q

coverage: ## Run tests with a core/ coverage report (fails under 80%)
	$(PYTEST) -q --cov --cov-report=term-missing

lint: ## Run ruff linter
	$(RUFF) check .

format-check: ## Check formatting with ruff
	$(RUFF) format --check .

typecheck: ## Run mypy on core/
	$(MYPY)

check: lint format-check typecheck test ## Run lint, format check, typecheck, and tests

release-check: check ## Run every automated release gate (incl. packaging metadata)
	appstreamcli validate --no-net data/$(APP_ID).metainfo.xml
	desktop-file-validate data/$(APP_ID).desktop

flatpak: ## Build Flatpak into local OSTree repo
	mkdir -p $(dir $(FLATPAK_BUILD_DIR))
	flatpak-builder --user --force-clean --disable-updates --install-deps-from=flathub \
		--repo=$(FLATPAK_REPO_DIR) --state-dir=$(FLATPAK_STATE_DIR) \
		$(FLATPAK_BUILDER_FLAGS) $(FLATPAK_BUILD_DIR) $(FLATPAK_MANIFEST)

flatpak-install: ## Build and install Flatpak for current user
	mkdir -p $(dir $(FLATPAK_BUILD_DIR))
	flatpak-builder --user --force-clean --disable-updates --install-deps-from=flathub --install \
		--repo=$(FLATPAK_REPO_DIR) --state-dir=$(FLATPAK_STATE_DIR) \
		$(FLATPAK_BUILDER_FLAGS) $(FLATPAK_BUILD_DIR) $(FLATPAK_MANIFEST)

flatpak-run: ## Run installed Flatpak
	flatpak run $(APP_ID)

flatpak-bundle: flatpak ## Export single-file .flatpak bundle to dist/
	mkdir -p $(DIST_DIR)
	flatpak build-bundle $(FLATPAK_REPO_DIR) $(FLATPAK_BUNDLE) $(APP_ID)

flatpak-clean: ## Remove Flatpak build outputs
	rm -rf $(FLATPAK_BUILD_DIR) $(FLATPAK_REPO_DIR) $(FLATPAK_BUNDLE)

pot: ## Regenerate the gettext template from the sources
	mkdir -p po
	xgettext --language=Python --keyword=_ --keyword=ngettext:1,2 \
		--from-code=UTF-8 --package-name=runciter --add-comments=Translators: \
		-o po/runciter.pot $$(find src -name '*.py' | sort)

translations: ## Compile po/*.po catalogs into the bundled locale directory
	@for po in po/*.po; do \
		[ -e "$$po" ] || continue; \
		lang=$$(basename $$po .po); \
		mkdir -p src/runciter/locale/$$lang/LC_MESSAGES; \
		msgfmt -o src/runciter/locale/$$lang/LC_MESSAGES/runciter.mo $$po; \
		echo "compiled $$lang"; \
	done

clean: flatpak-clean ## Remove build and packaging artifacts
	rm -rf build dist
