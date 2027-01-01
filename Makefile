# Claw — dev tasks.
#
#   make test         the default suite: fast, offline, ZERO `claude` CLI calls
#   make smoke        drive the RUNNING app on :8848 (mostly free; needs it started)
#   make test-live    the quota-burning tests. Deliberate, never in CI.
#   make typecheck    both voice-app tsconfig projects
#   make build        voice-app production build
#   make check        what CI runs: test + typecheck + build
.PHONY: test smoke test-live typecheck build check install-dev clean \
	bench bench-compare bench-inventory bench-agentic bench-reliability

PY := .venv/bin/python

test:
	./scripts/test.sh

# End-to-end against the app you already have running on :8848 (start it with
# ./scripts/claw.sh). Skips cleanly if nothing is listening — it never starts a
# second core on the port. Health/skills/agents/jobs/status cost ZERO tokens; the
# one real /ask turn is cheap, and an out-of-quota reply PASSES (degrading honestly
# is the contract).
smoke:
	$(PY) -m pytest tests/test_live.py -m live -k "not claude_cli_is_installed"

# Calls the real `claude` CLI. BURNS SUBSCRIPTION QUOTA. Never wire this into CI.
test-live:
	./scripts/test.sh --live

# ClawBench (bench/README.md) — the scored gate for brain changes. BURNS QUOTA:
# one scenario is one real turn. `bench-inventory` is free and prints the bill first.
bench-inventory:
	$(PY) -m bench.run --inventory --profile full

bench:
	$(PY) -m bench.run --profile core

# router vs agentic on identical scenarios: the A/B that decides brain_mode.
bench-compare:
	$(PY) -m bench.run --profile core --compare

# Agentic metrics (pass^k, trajectory match, injection attack rate, latency) from the
# newest run. FREE: it re-reads results.json. `bench-reliability` is the 3-trial run
# that makes pass^k mean something — ~93 turns. The core it boots runs in dry_act, so
# the agent's clicks and key presses are traced but never reach this machine.
bench-agentic:
	$(PY) -m bench.agentic

bench-reliability:
	HF_HUB_OFFLINE=1 $(PY) -m bench.run --profile core --trials 3
	$(PY) -m bench.agentic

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
