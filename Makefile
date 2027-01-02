# Local developer loop over the toolkit CI runs (XoRHub/waas-core-images,
# read from the sibling checkout WAAS_CORE_IMAGES_DIR).
#
#   make build IMAGE=firefox      # any variant of the manifests
#   make run   IMAGE=firefox      # VNC on localhost:15901, password devpassword
#   make smoke IMAGE=firefox      # the CI smoke test against the local build
#   make lint                     # hadolint + shellcheck + actionlint (docker)
#   make test                     # catalog unit tests (uv)
#   make catalog VERSION=0.4.0    # catalogs/0.4/catalog.yaml, schema-validated
#   make kasm-catalog             # catalogs/<X.Y>/catalog-kasmweb.yaml
#   make registry                 # site/: the GitHub Pages artifact (pages.yml)
#   make schema-sync              # re-vendor the waas catalog schema
#
# A variant built on a core pulls the ref pinned in images.yaml's
# `cores:`. CORE_REF replaces it with a core built locally in the
# sibling checkout, e.g.
# `CORE_REF=waas-local/core-ubuntu-noble:dev make build IMAGE=firefox`.
# An in-pipeline parent (devtools <- ubuntu-desktop-noble) is always the
# local :dev tag: build it first.

IMAGE    ?= firefox
REGISTRY ?= waas-local
TAG      := $(REGISTRY)/$(IMAGE):dev
CORE_REF ?=
VERSION  ?=
# Extra `docker build` flags for local quirks (--network host, --no-cache).
BUILD_FLAGS ?=
WAAS_CORE_IMAGES_DIR ?= ../waas-core-images
export WAAS_CORE_IMAGES_DIR

TOOLKIT  := $(WAAS_CORE_IMAGES_DIR)/.github/actions
PIPELINE := uv run $(TOOLKIT)/pipeline/generate_pipeline.py

# A parse-time guard, so it fires whatever the goal — except for the kasm
# catalog and the registry, which need none of the toolkit (Docker Hub,
# the mapping, the committed catalogs and the vendored schema only).
# Without this exemption their CI jobs (catalog-kasmweb.yml, pages.yml)
# would have to clone waas-core-images purely to get past this line.
GOALS := $(or $(MAKECMDGOALS),build)
ifneq ($(filter-out kasm-catalog kasm-catalog-publish registry,$(GOALS)),)
ifeq ($(wildcard $(TOOLKIT)/pipeline/generate_pipeline.py),)
$(error core toolkit not found at $(TOOLKIT): clone git@github.com:XoRHub/waas-core-images.git next to this repo or set WAAS_CORE_IMAGES_DIR)
endif
endif

# The matrix entry of IMAGE (IMG_*/SMOKE_* contract), as CI resolves it.
ENTRY = $(PIPELINE) --all --output github-matrices.json >/dev/null && \
	jq -c --arg n '$(IMAGE)' '[.layer0[], .layer1[], .layer2[]] | map(select(.IMG_NAME == $$n))[0]' github-matrices.json
BASE_IMAGE = $$($(ENTRY) | jq -r --arg r '$(REGISTRY)' --arg c '$(CORE_REF)' \
	'if .IMG_PARENT != "" then "\($$r)/\(.IMG_PARENT):dev" elif $$c != "" then $$c else .IMG_BASE_IMAGE end')

.PHONY: build run smoke lint test catalog kasm-catalog kasm-catalog-publish \
	registry schema-sync clean

build:
	docker build $(BUILD_FLAGS) --build-arg BASE_IMAGE=$(BASE_IMAGE) -t $(TAG) $$($(PIPELINE) --build-flags $(IMAGE))

run: build
	docker run --rm -it \
		--read-only --cap-drop ALL --security-opt no-new-privileges \
		--tmpfs /tmp --tmpfs /home/waas_user:mode=1777 \
		-p 15901:5901 \
		-e WAAS_DESKTOP_PASSWORD=devpassword \
		$(TAG)

smoke: build
	@eval "$$($(ENTRY) | jq -r 'to_entries[] | select(.key | startswith("SMOKE_")) | "export \(.key)=\(.value | tostring | @sh)"')" && \
	SMOKE_IMAGE=$(TAG) sh $(TOOLKIT)/build/smoke_test.sh

lint:
	$(PIPELINE) --all --output github-matrices.json >/dev/null
	docker run --rm -v "$(CURDIR):/mnt" -w /mnt ghcr.io/hadolint/hadolint:v2.19.0-alpine \
		hadolint --failure-threshold warning $$(find desktop apps -name Dockerfile -o -name Dockerfile.generated)
	docker run --rm -v "$(CURDIR):/mnt" -w /mnt koalaman/shellcheck:stable -S warning \
		ci/*.sh shared/*/*.sh apps/*/rootfs/usr/local/bin/* apps/*/rootfs/etc/waas/entrypoint.d/*.sh
	docker run --rm -v "$(CURDIR):/repo" -w /repo rhysd/actionlint:1.7.12 -color

test:
	uv run --with pyyaml==6.0.2 --with jsonschema==4.26.0 python -m unittest discover -s ci/tests -v

catalog:
	@test -n "$(VERSION)" || { echo "usage: make catalog VERSION=X.Y.Z"; exit 1; }
	uv run ci/generate_catalog.py --version $(VERSION)
	uv run ci/validate_catalog.py catalogs/$(basename $(VERSION))/catalog.yaml

# --- kasm catalog ---------------------------------------------------------
# catalogs/<X.Y>/catalog-kasmweb.yaml — the upstream docker.io/kasmweb
# images, the one catalog here whose images this repo does not build. X.Y
# is images.yaml's `release:`, the same minor catalog.yaml is keyed on, so
# a waas chart derives both URLs from its own appVersion minor. Decoupled
# from an image release: regenerated on a schedule, not by release.yml
# (.github/workflows/catalog-kasmweb.yml). KASM_PROBE=1 adds the Docker
# hardening probe and the KasmVNC defaults extraction, both from the same
# pulled image (slow, needs Docker — CI only).
RELEASE_MINOR := $(shell sed -nE 's/^release: *"?([0-9]+\.[0-9]+)"?.*$$/\1/p' images.yaml)
KASM_CATALOG  := catalogs/$(RELEASE_MINOR)/catalog-kasmweb.yaml
KASM_PROBE    ?=

kasm-catalog:
	uv run ci/generate_kasm_catalog.py --output $(KASM_CATALOG) $(if $(KASM_PROBE),--probe-hardening)
	uv run ci/validate_catalog.py $(KASM_CATALOG)

# CI only: commit the regenerated file to main via the Contents API.
kasm-catalog-publish: kasm-catalog
	sh ci/commit_catalog.sh $(KASM_CATALOG) "chore(catalog): regenerate $(KASM_CATALOG)"

# --- registry (GitHub Pages) ----------------------------------------------
# site/ as pages.yml deploys it: catalog.json (the latest patch of every
# published minor of every image, merged from the per-minor catalogs,
# schema-validated), the
# vendored schema, and catalogs/ mirrored at the raw.githubusercontent
# layout. The committed files of site/ (index.html, favicon.svg, fonts/, img/) are
# the browsable page and are never removed here.
registry:
	rm -rf site/catalog.json site/schema site/catalogs
	uv run ci/build_registry.py --output site/catalog.json
	uv run ci/validate_catalog.py site/catalog.json
	mkdir -p site/schema
	cp ci/schema/v1.schema.json site/schema/
	cp -R catalogs site/

schema-sync:
	sh ci/sync_schema.sh

clean:
	docker rmi -f $(TAG) 2>/dev/null || true
