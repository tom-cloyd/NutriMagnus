.PHONY: help devserver build push push-release release-linux upload-manual upload-starter vm-setup build-windows upload-windows release-windows release-all clean starter-data smoke-upgrade

# Prints a usage summary of the available commands.
help:
	@echo 'Makefile for NutriMagnus (numa)'
	@echo ''
	@echo 'Usage:'
	@echo '   make devserver      build (manual + PyInstaller binary) and run it locally'
	@echo '   make build          regenerate user-manual.html, then build the Linux binary'
	@echo '   make push           git push origin main (source only, never publishes a release)'
	@echo '   make starter-data   regenerate starter_data.json from "*"-marked DB content'
	@echo '   make smoke-upgrade  build, then start it on old-schema DB copies (see scripts/smoke_test_upgrade.py)'
	@echo '   make push-release   starter-data + smoke-upgrade + push + release-linux, in that order'
	@echo '   make release-linux  build, then create a GitHub release and upload the binary'
	@echo '   make upload-manual  rebuild the User Manual, sign it, and publish it on its own (no program release)'
	@echo '   make upload-starter check, sign and publish the committed starter_data.json on its own (no program release)'
	@echo '   make vm-setup       one-time: start the Windows build VM, serve setup files for it'
	@echo '   make build-windows  build the Windows .exe via the headless build VM (needs vm-setup once)'
	@echo '   make upload-windows upload dist-windows/nutrimagnus.exe to the latest GitHub release'
	@echo '   make release-windows build-windows + upload-windows'
	@echo '   make release-all    push-release, then release-windows -- asks you for anything it needs'
	@echo '   make clean          remove build/, dist/, dist-windows/'
	@echo ''

# ── Linux build ───────────────────────────────────────────────────────────────
# Packages web/launcher.py (starts uvicorn, opens a browser tab) into a single
# executable via nutrimagnus.spec — a hand-maintained spec (not auto-generated;
# see its own comments), since it bundles web/templates, web/static, the
# manual source/output, and oxalate.db as data alongside the app.
devserver: build
	./dist/nutrimagnus

build:
	.venv/bin/python3 scripts/build_manual.py
	.venv/bin/pyinstaller nutrimagnus.spec

# ── Push: source only, no release ─────────────────────────────────────────────
# The safe default. .github/workflows/release.yml is manual-trigger only, so
# this can never publish a release or binary no matter what version.py says —
# it's just `git push`, made explicit so "push" and "publish a release" are
# never the same reflex.
push:
	git push origin main

# ── Linux: create a GitHub release and upload the binary ─────────────────────
# Manual/local use (e.g. testing a release without waiting on CI, or firing
# one on purpose — see push-release below). Requires GITHUB_TOKEN (a personal
# access token with repo write scope) in the environment.
release-linux: build
	python3 scripts/create_release.py

# ── Regenerate starter_data.json from any "*"-marked content ─────────────────
# See README-numa-documentation.md, Maintenance: "Updating starter/demo data
# before a release" for the full mechanism. Only needs your own local
# database (where the "*"-marked foods/pantry/recipes actually live) — never
# runs in CI, which has no such database. A no-op if nothing new was starred
# since the last run. If it DOES produce a change, this stops push-release
# rather than silently pushing a release that doesn't include it, or
# silently committing a data change on your behalf — go review and commit
# numa_app/services/starter_data.json yourself, then re-run push-release.
starter-data:
	.venv/bin/python3 scripts/export_starter_data.py
	@git diff --quiet numa_app/services/starter_data.json || { \
	    echo ""; \
	    echo "starter_data.json changed -- review and commit it, then re-run push-release:"; \
	    echo "  git diff numa_app/services/starter_data.json"; \
	    echo "  git add numa_app/services/starter_data.json"; \
	    echo "  git commit -m 'Update starter data'"; \
	    exit 1; \
	}

# ── Push + publish: push source, then build and publish a public release ─────
# Deliberate, explicit step — only run this when you actually want a
# downloadable release live on GitHub. smoke-upgrade runs before push, so a
# broken DB migration stops the release before anything leaves this machine.
push-release: starter-data smoke-upgrade push release-linux

# ── Database-upgrade smoke test ───────────────────────────────────────────────
# Builds, then starts dist/nutrimagnus on a DB made by the previous release's
# source and on a copy of your live DB, in throwaway dirs. Stops push-release
# before anything is pushed if a migration crashes or loses rows. Add older
# backups with: .venv/bin/python3 scripts/smoke_test_upgrade.py --db PATH ...
smoke-upgrade: build
	.venv/bin/python3 scripts/smoke_test_upgrade.py

# ── Windows: first-time VM setup (run once after importing the dev VM) ────────
# Starts an HTTP server so the Windows VM can download the SSH key and setup script,
# then opens virt-manager so you can log into the VM and paste a single command.
#
# Inside the VM, open PowerShell and run:
#   powershell -ExecutionPolicy Bypass -Command "iwr 'http://192.168.122.1:8765/scripts/vm-setup.ps1' -OutFile $env:TEMP\vm-setup.ps1; & $env:TEMP\vm-setup.ps1"
vm-setup:
	@test -f ~/.ssh/numa_build_key || \
	    ssh-keygen -t ed25519 -f ~/.ssh/numa_build_key -N "" -C "numa-build@$$(hostname)"
	@echo ""
	@echo "==> SSH public key (~/.ssh/numa_build_key.pub):"
	@cat ~/.ssh/numa_build_key.pub
	@echo ""
	@cp ~/.ssh/numa_build_key.pub numa_build_key.txt
	@echo "==> Starting VM '${NUMA_VM_NAME:-NutriMagnus-Build}'..."
	@virsh start "$${NUMA_VM_NAME:-NutriMagnus-Build}" 2>/dev/null || true
	@echo ""
	@echo "==> Opening virt-manager so you can log into the VM..."
	@virt-manager --connect qemu:///system \
	    --show-domain-console "$${NUMA_VM_NAME:-NutriMagnus-Build}" &
	@echo ""
	@echo "==> Serving setup files at http://192.168.122.1:8765/"
	@echo "    (keep this running; Ctrl+C when setup is complete)"
	@echo ""
	@echo "    Inside the VM, open PowerShell as Administrator and paste this one line:"
	@echo ""
	@echo '    powershell -ExecutionPolicy Bypass -Command "iwr '"'"'http://192.168.122.1:8765/scripts/vm-setup.ps1'"'"' -OutFile $$env:TEMP\vm-setup.ps1; & $$env:TEMP\vm-setup.ps1"'
	@echo ""
	python3 -m http.server 8765 --directory .

# ── Windows: automated build (headless VM, SSH, PyInstaller) ─────────────────
# Requires vm-setup to have been run once.
# Override VM name: NUMA_VM_NAME="My VM" make build-windows
#
# Builds the manual first, exactly as the `build` target does. user-manual.html
# is generated and gitignored, but nutrimagnus.spec bundles it -- and unlike the
# Linux path, build-windows.sh just tars up the working tree, so a missing
# user-manual.html fails the PyInstaller run inside the VM. From a fresh clone
# that file does not exist yet, so this cannot be left implicit.
build-windows:
	.venv/bin/python3 scripts/build_manual.py
	./scripts/build-windows.sh

# ── Windows: upload dist-windows/nutrimagnus.exe to latest GitHub release ────
upload-windows:
	@test -f dist-windows/nutrimagnus.exe || \
	    (echo "ERROR: dist-windows/nutrimagnus.exe not found. Run 'make build-windows' first." && exit 1)
	@test -n "$$GITHUB_TOKEN" || \
	    (echo "ERROR: GITHUB_TOKEN is not set." && exit 1)
	$(eval RELEASE_ID := $(shell curl -s \
	    -H "Authorization: Bearer $$GITHUB_TOKEN" \
	    -H "Accept: application/vnd.github+json" \
	    "https://api.github.com/repos/tom-cloyd/NutriMagnus/releases?per_page=30" \
	    | python3 -c "import json,sys; print(next(r['id'] for r in json.load(sys.stdin) if r['tag_name'].startswith('v')))"))
	@echo "==> Uploading nutrimagnus.exe to GitHub release $(RELEASE_ID)..."
	curl -s -X POST \
	    -H "Authorization: Bearer $$GITHUB_TOKEN" \
	    -H "Accept: application/vnd.github+json" \
	    -H "Content-Type: application/octet-stream" \
	    --data-binary "@dist-windows/nutrimagnus.exe" \
	    "https://uploads.github.com/repos/tom-cloyd/NutriMagnus/releases/$(RELEASE_ID)/assets?name=nutrimagnus.exe"
	@echo ""
	@echo "Done. https://github.com/tom-cloyd/NutriMagnus/releases"

# ── Windows: full release (build + upload) ───────────────────────────────────
release-windows: build-windows upload-windows

# ── Full release: Linux then Windows, interactive ────────────────────────────
# A script, not prerequisites, so the two steps can never run in parallel
# (make -j) and it can stop and ask: token, uncommitted changes, go-ahead,
# and retry/stop if the Windows build fails after Linux is already out.
release-all:
	./scripts/release-all.sh

# ── User Manual: publish on its own, no program release ──────────────────────
# Rebuilds user-manual.html, signs it, and uploads it to the rolling
# "manual-latest" release. Bump line 3 of user-manual.md first. Needs
# GITHUB_TOKEN, like release-linux. `make upload-manual DRY=1` builds and
# signs without uploading.
upload-manual:
	.venv/bin/python3 scripts/publish_manual.py $(if $(DRY),--dry-run,)

# ── Publish the starter foods and recipes on their own ───────────────────────
# Checks the committed starter_data.json (and runs its tests), signs it, and
# uploads it to the rolling "starter-latest" release, so users get new starter
# items without a program update. Run `make starter-data` and commit first.
# Needs GITHUB_TOKEN. `make upload-starter DRY=1` checks and signs only.
upload-starter:
	.venv/bin/python3 scripts/publish_starter_data.py $(if $(DRY),--dry-run,)

# ── Clean ─────────────────────────────────────────────────────────────────────
# Note: nutrimagnus.spec is NOT removed here — it's hand-maintained and committed.
clean:
	rm -rf build/ dist/ dist-windows/
