# Claw — dev tasks.
#
#   make test         the default suite: fast, offline, ZERO `claude` CLI calls
#   make test-live    the quota-burning tests. Deliberate, never in CI.
#   make typecheck    both voice-app tsconfig projects
#   make build        voice-app production build
#   make check        what CI runs: test + typecheck + build
.PHONY: test test-live typecheck build check install-dev clean

PY := .venv/bin/python

test:
	./scripts/test.sh

# Calls the real `claude` CLI. BURNS SUBSCRIPTION QUOTA. Never wire this into CI.
test-live:
	./scripts/test.sh --live

install-dev:
	$(PY) -m pip install -r requirements-dev.txt

typecheck:
	cd voice-app && npx tsc --noEmit -p tsconfig.node.json
	cd voice-app && npx tsc --noEmit -p tsconfig.web.json

build:
	cd voice-app && npm run build

check: test typecheck build

clean:
	rm -rf .pytest_cache tests/__pycache__ core/__pycache__
