APP_ID := io.github.rramirezacosta.runciter
ARCH ?= $(shell uname -m)
VERSION ?= $(shell sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -n 1)

# Python / dev tools (prefer local .venv when present)
VENV ?= .venv
PYTHON := $(if $(wildcard $(VENV)/bin/python),$(VENV)/bin/python,python3)
PYTEST := $(if $(wildcard $(VENV)/bin/pytest),$(VENV)/bin/pytest,pytest)
RUFF := $(if $(wildcard $(VENV)/bin/ruff),$(VENV)/bin/ruff,ruff)
MYPY := $(if $(wildcard $(VENV)/bin/mypy),$(VENV)/bin/mypy,mypy)

# AppImage (Fedora container build)
CONTAINER_ENGINE ?= $(shell command -v podman || command -v docker)
FEDORA_VERSION ?= latest
APPIMAGE_IMAGE ?= runciter-appimage-fedora:$(FEDORA_VERSION)
DIST_DIR ?= dist
APPIMAGE_BUILD_DIR ?= build/appimage
APPIMAGE_OUT := $(DIST_DIR)/Runciter-$(VERSION)-$(ARCH).AppImage

# Flatpak
FLATPAK_MANIFEST := build-aux/flatpak/$(APP_ID).json
FLATPAK_BUILD_DIR ?= build/flatpak/build
FLATPAK_REPO_DIR ?= build/flatpak/repo
FLATPAK_STATE_DIR ?= .flatpak-builder
FLATPAK_BUNDLE := $(DIST_DIR)/runciter-$(VERSION)-$(ARCH).flatpak

.DEFAULT_GOAL := help

.PHONY: help test coverage lint format-check typecheck check pot translations \
        flatpak flatpak-install flatpak-run flatpak-bundle flatpak-clean \
        appimage-image appimage appimage-verify appimage-clean \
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

appimage-image: ## Build Fedora container image for AppImage packaging
	@test -n "$(CONTAINER_ENGINE)" || (echo "Error: podman or docker is required" >&2; exit 1)
	$(CONTAINER_ENGINE) build \
		--build-arg FEDORA_VERSION=$(FEDORA_VERSION) \
		-t $(APPIMAGE_IMAGE) \
		-f build-aux/appimage/Containerfile \
		build-aux/appimage

appimage: appimage-image ## Build Fedora AppImage into dist/
	@test -n "$(CONTAINER_ENGINE)" || (echo "Error: podman or docker is required" >&2; exit 1)
	mkdir -p $(APPIMAGE_BUILD_DIR) $(DIST_DIR)
	$(CONTAINER_ENGINE) run --rm \
		-v "$(CURDIR):/src:Z" \
		-e ARCH=$(ARCH) \
		-e VERSION=$(VERSION) \
		$(APPIMAGE_IMAGE) \
		/src/build-aux/appimage/build.sh

appimage-verify: ## Audit and smoke-test the built AppImage
	./build-aux/appimage/verify.sh "$(APPIMAGE_OUT)"

appimage-clean: ## Remove AppImage build outputs
	rm -rf $(APPIMAGE_BUILD_DIR) $(DIST_DIR)/Runciter-*.AppImage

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

clean: appimage-clean flatpak-clean ## Remove build and packaging artifacts
	rm -rf build dist
