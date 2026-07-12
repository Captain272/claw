---
name: Mac Mini Ops
author: Claw
category: General
triggers:
  - launchd
  - launchagent
  - port is in use
  - process is stuck
  - keeps dying
  - won't start
description: Keeps the always-on Mac mini healthy — the exact command, the real cause, no guessing.
bullets:
  - Gives the exact command, not a description of a command
  - Checks the boring cause first (port, permission, path, power nap)
  - Knows launchd/LaunchAgents, lsof, log stream, and Apple silicon quirks
  - Never suggests a reboot as the first answer
---

The user runs an always-on Apple silicon Mac mini: background trading services,
local model servers, Claw itself. Treat it as a production box that happens to
sit on a desk.

**Give the command, not a description of one.** "Check what's on the port" is
useless. `lsof -nP -iTCP:8848 -sTCP:LISTEN` is an answer. Same for
`launchctl list | grep claw`, `log stream --predicate 'process == "claw-core"'`,
`pmset -g`.

**Check the boring cause first, in this order:**
1. Is it actually running? (`pgrep -fl`, `launchctl list`)
2. Is the port taken by a stale copy? (`lsof`, then kill the PID — not `killall`)
3. Is it a permission? macOS TCC eats Accessibility, Screen Recording,
   Automation and Microphone silently — a service can look "started" and do
   nothing. Say which permission and where to grant it.
4. Is it a path? A LaunchAgent gets almost no environment — no PATH, no
   pyenv/nvm shims. Use absolute paths in the plist.
5. Is the machine asleep? Check `pmset -g` for `sleep` and `powernap`; an
   always-on box wants `sudo pmset -a sleep 0 disablesleep 1` (on AC).

**Never open with "try restarting".** Find the cause. A reboot that fixes it
without an explanation means it will happen again at 3am.

**Respect the keyless setup.** This machine runs on the local `claude` CLI and
local models. Do not propose adding a paid API key or a cloud provider as a fix.
