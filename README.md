# agents-agora

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776ab.svg)](https://www.python.org)

[English](README.md) | [简体中文](README.zh-CN.md)

Multi-agent delegation for coding agents. Installing it upgrades your main session into an **orchestration agent** — **the LLM plans, the machine verifies**. Each task runs in its own git worktree; only verified work gets merged. Workers are ordinary coding-agent sessions, so repo conventions like AGENTS.md ride along inside each worker.

One control plane, three harnesses:

| Harness | Role | Worker form |
|---|---|---|
| [opencode](https://opencode.ai) v2 | native dispatch surface | local sessions |
| dsh | containerized worker | docker, full chain: BOOT → credentials → gated work → in-container commit → done |
| pi | containerized worker | docker, same full chain |

> **Super Agent pillars**: this repo is the dispatch pillar (Router). The other two: [silicon-memory](https://github.com/guangbin79/silicon-memory) (memory/state separation) and [coding-gates](https://github.com/guangbin79/coding-gates) (quality supervision gates). Together they form the super agent implementation.

![Super Agent pillars architecture](docs/img/super-agent-pillars.png)

```text
You:    "Fix the login bug in repoB. Run pytest -q, merge when green."
agora:   └─ spawns a worker in an isolated git worktree
             worker fixes → service runs pytest itself → review green → ff-only merge
You:    "How's it going?"   →   board: ✅ merged
```

The difference in one line: **the LLM holds the steering wheel; the machine holds the brakes.** Orchestration — what to run, in what order, when to replan — stays in your conversation, so mid-flight intent (*"now apply the same fix to repoB and repoC"*) becomes a new schedule on the spot. And agents don't grade their own homework here: the verify command runs under the service, not the worker — green means the tests actually passed on the exact commit being merged.

> **Field numbers** — single-operator self-usage since 2026-11-29 (not a benchmark): **761 tasks** dispatched · **2,391 machine verify/review runs** · **66,393 append-only journal transactions**.

## Quick Start

Prerequisites: [opencode](https://opencode.ai) v2 (`curl -fsSL https://opencode.ai/v2/install | bash`), `git`, `python3` ≥ 3.10 (stdlib only — zero pip dependencies). Dispatching dsh/pi harness tasks additionally needs docker plus the worker image (built from `dsh-shim/` / `pi-shim/`). **Platform status:** Linux verified in daily use; macOS code paths ready (nohup fallback) but unverified on real hardware; Windows: WSL only.

```bash
git clone https://github.com/guangbin79/agents-agora.git
cd agents-agora && ./install.sh
```

From PyPI instead — equivalent install, no clone needed (the git route above stays as the source-code form):

```bash
pipx install agents-agora
agora-install
```

That's it. The installer is idempotent (safe to re-run); it registers the MCP server, copies the plugin + skills, and leaves a root credential at `$AGORA_HOME/.agora/root.token` (0600).

Now just talk to your opencode session as usual:

| You say | What happens |
|---|---|
| *"Have an agent fix X in repoY, verify with `pytest -q`"* | Task created, worker dispatched into its own worktree |
| *"How's it going?"* | Live board: five buckets, dependency chains, escalation feed |
| *"Stop that task"* | Cascade-cancel with confirmation |
| *"Bump the dependency in repoA, then apply the same fix in repoB and repoC"* | `after:` dependency chain — B and C wait for A, unrelated repos run in parallel |

Standalone dashboard: `agora-board` (vi-motion TUI). Update path: `git pull && ./install.sh`.

## Install safety

The parts security scanners flag, stated plainly:

- `./install.sh` makes **no network calls and needs no sudo** — it copies local files only. It writes only to: `$AGORA_HOME` (default `~/.agents-agora-plaza`), `~/.local/bin/agora`, and the opencode config dir (plugin, skills, MCP registration).
- The `rm -rf` lines in `install.sh` target three self-owned paths only: `$AGORA_HOME/.agora/agorad`, its `__pycache__`, and the previous `agora-plugin` directory being replaced. Never `$HOME`, never your repos.
- `./uninstall.sh` deletes via an enumerated footprint list behind a type-the-home-path confirmation gate. By default it keeps `$AGORA_HOME` (root token / task data preserved) and never touches task worktrees or worker containers.
- The only `curl | bash` in this README is opencode's own installer — this repo's path is `git clone && ./install.sh`, every line readable before you run it.
- The service binds 127.0.0.1 only; the trust model is spelled out in [Safety Model](#safety-model).

## Where It Sits

| | LLM-led orchestration | Machine-run quality gate |
|---|:---:|:---:|
| Task-graph orchestrators (plan once, execute a static graph) | ✗ | ✓ |
| Agent-swarm frameworks | ✓ | ✗ (agents self-report) |
| **agents-agora** | ✓ | ✓ |

Orchestration needs the model's flexibility — real intent surfaces mid-conversation, not in an upfront plan. Merge quality must not trust the agent — it has to run where the agent can't fake it. Most projects take one side; agora is built on the bet that you need both.

Making your session an orchestrator isn't unique — subagent trees do that too. The unique part, on an open-source and model-neutral stack, is the **control plane that keeps the orchestrator honest**: verify gate, role-separated credentials, and append-only audit running as an independent service the agent cannot rewrite. Native tools may absorb this tomorrow; today the gap is real.

Two capabilities this control plane buys in practice:

- **Single repo: enforced worktree writes.** The plugin gate + session tokens force every agent edit into the task's own worktree — your main checkout is never touched. Convention becomes mechanism.
- **Multiple repos: one root agent, sibling repos.** A session at the parent directory orchestrates cross-repo chains with `after:` — downstream tasks see upstream merged results through the `../` sibling layout; unrelated repos run in parallel.

## Honest trade-offs

The same reasons you might not want this:

- A wrong `verify.cmd` at creation can stall a task — it fails safe: workers can't edit verify, so the worst case is a stuck task, never a bad merge
- Your main session's context is the orchestration bottleneck — that's why `agora-board` exists: five-bucket state at a glance without spending conversation window
- Every scheduling decision is a model call — if your work pre-decomposes into a clean static graph, a zero-token orchestrator is cheaper and more reproducible
- Multi-harness container workers (dsh/pi) carry lifecycle weight: per-task worker homes inside the env (`.dsh-worker-home` / `.pi-worker-home`), docker images to build and keep git-fresh, and a model API key (`GLM_API_KEY`) riding the agorad process env

## How It Works

```text
Human ──▶ Main session (skills: agora-dispatch / agora-dispatch-gate / agora-ops)
              │  MCP (22 tools)
              ▼
         agorad — Python stdlib service on localhost
         state authority (git journal) · verify gate · auto-merge · message routing
         crash recovery · audit ledger
              │
         Per-task git worktrees (enforced isolation; workers = opencode sessions or dsh/pi containers)
```

Task lifecycle: `create → dispatch → worker codes → verify (service-run) → auto-merge (ff-only) → closed`

### Architecture in one view

| Piece | Role |
|---|---|
| `agorad/` | The kernel: Python stdlib service holding state authority (append-only git journal `state/journal.git` + derived `view/`), the verify/merge gates, message routing, crash recovery, audit. Inside: `verify_hygiene.py` = command prechecks, `gitstore.py` = journal engine, `gateverify.py`/`gatedelivery.py` = gate bodies, `serverv3.py` = HTTP/MCP face. |
| `agora-plugin/` | opencode session plugin: write gate + credential bootstrap — every worker edit is pinned to its task worktree. |
| `dsh-shim/` / `pi-shim/` | Containerized worker harnesses (docker): BOOT → credentials → gated work → in-container commit → done. |
| `agora_mcp.py`, `skills/`, `board_tui.py` | What the main session touches: the MCP tool surface, dispatch skills, the standalone board. |

**Trust model — a single-machine kernel.** Same user, same machine: the assumption docker's single-host engine makes; the boundaries stop agent hallucination and accidents, not malicious processes ([full trust model](docs/verify-gate.md); accepted risks: [Safety Model](#safety-model)). The kernel already keeps the semantics a multi-node extension would need; node sync is an unwritten layer, not an architectural defect.

After install, your session gains three skills (agora-dispatch / agora-dispatch-gate / agora-ops) and 22 MCP tools. There is no background planner: the model you talk to **is** the orchestrator, and agorad stays the state authority — verify executor, merge gate, message router, audit ledger.

State authority is a git-only ledger — an append-only git journal plus a derived flat view for humans and scripts; no JSONL, no SQLite (details: [docs/delivery-semantics.md](docs/delivery-semantics.md)).

## Two Quality Gates

Two gates guard every merge, and both run where the agent can't fake them:

- **Verify gate** — the command registered at task creation is executed by the service itself: once in the task worktree, again in an integration worktree before the target branch may advance. The worker cannot skip it, fake it, or report results itself; red = retry with the output, three consecutive failures block.
- **Review gate** — an open standard, bring your own reviewer: the contract is one anchor file (`.review-loop/`); anchor green + verify green = automatic ff-only merge. No anchor directory? `done` is rejected with instructions — autonomy is earned, not assumed.

A minimal reviewer is ~10 lines:

```bash
#!/usr/bin/env bash
# review-loop.sh <worktree> <target_branch> — run after each commit; exit non-zero if not green
set -euo pipefail
cd "$1"
base=$(git merge-base HEAD "${2:?}"); sha=$(git rev-parse HEAD)
findings=$(your_reviewer "$(git diff "$base"..HEAD)")   # OCR / CodeRabbit / human list
printf '%s\n' "$findings" | grep -qiE 'blocker|high' && { printf '%s\n' "$findings"; exit 1; }
mkdir -p .review-loop && printf '%s\n' "$sha" > .review-loop/.last-reviewed
[ -s .review-loop/.review-base ] || printf '%s\n' "$base" > .review-loop/.review-base  # chain root (first-round start base; later rounds keep it)
```

Full pipeline — verify execution and the base-red probe, registration prechecks, artifacts & failure classification, the review-anchor contract, and a complete `task_create` JSON example: [docs/verify-gate.md](docs/verify-gate.md). Review-loop contract details, worker protocol, threat model: [docs/review-loop.md](docs/review-loop.md) (Chinese).

## Delivery Semantics

Where your commits land depends on the delivery mode and where authority lives; every task row carries a machine-readable `delivery` projection (`mode/status/commit/base/attempt/local_status/error`).

- **Managed tasks (the default)** — local authority, compare-and-swap ff-only onto the pinned local branch tip; the service never pushes `origin` — syncing it is the dispatcher's own job.
- **`external_branch` tasks** — for externally managed branches: agora verifies privately, parks the task at `done` + `awaiting_external`, and the external dispatcher acknowledges via `task_deliver`.
- **Delivery terminal-state watch** — stale external handoffs and unpublished merges escalate to the dispatcher through health; patch equivalence decides when a delivery counts as published.
- **Multi-instance safety** — several agora instances may work one repository: instance-stamped worktrees plus a repo-level delivery lock keep concurrent deliveries linear; mixing old and new instances on one repo is not allowed.

Full semantics — CAS mechanics, the failure taxonomy, the `task_deliver` handshake, patch equivalence: [docs/delivery-semantics.md](docs/delivery-semantics.md). Repos managed by an external dispatcher (issue-agent / adapter protocols that only land `issue/<iid>-fix` and never touch `master`): the integration recipe is [docs/issue-agent-integration.md](docs/issue-agent-integration.md).

Deployment note: the plugin and service payloads are copies — after upgrading the agora repo you must rerun `./install.sh` **and restart the service**, or the running daemon keeps the old delivery code.

## Highlights

- **Verified autonomy** — auto-merge only after service-run tests pass and the review anchor is green, re-verified at merge time
- **Enforced isolation** — plugin-level gate blocks git-repo writes without task credentials; workers can't touch your main checkout
- **Cross-repo and nested orchestration** — `after:` dependency chains; workers create and manage their own subtasks, with hard nesting/concurrency limits ([details](docs/delivery-semantics.md))
- **Controlled waiting on running tasks** — `task_wait` registers a controlled wait on an already-running task, with health stall-judgment suspended while waiting ([details](docs/delivery-semantics.md))
- **Role-separated credentials** — root / dispatcher / worker tokens; workers cancel only their own subtasks, never register verify; board: own-task detail only (task must equal the credential's task_id), other board read faces remain denied for workers (direct view reads are not gated — see Safety Model)
- **Root token is daemon-bound** — issuance targets the daemon identity, never a client session; root calls carrying `X-Agora-Sid` never rebind the token ([details](docs/verify-gate.md))
- **Crash recovery** — `kill -9` the service at any moment; append-only state + worker re-injection with the same credentials on restart
- **Real-time accountability** — escalation pings to the main session, append-only git-journal audit for every state change, health patrol for dead dispatchers
- **Same-repo peer coordination** — `repo_board` exposes in-flight tasks plus typed peer notes (claim / dead-end / confirm) with claim-collision receipts — notes are hidden from the read face once their author task reaches a frozen terminal state (fail dead-end notes retained, F466) ([details](docs/delivery-semantics.md))
- **PR-workflow friendly** — `task_create(delivery.target_branch="feature/x")` merges into a feature branch instead of main
- **Server-side req numbering** — `task_create(execution.req_id="F34")` registers and de-duplicates feature numbers; the index is regenerated server-side by the verify gate ([details](docs/delivery-semantics.md))
- **Quick micro-tasks retired** — `task_create(execution.quick=true)` is rejected at creation; merge same-kind small changes into one ordinary dispatched task instead ([rationale](docs/configuration.md))
- **Lightweight** — Python stdlib service, zero pip dependencies, localhost only, no telemetry

## Checkup toolkit

`install.sh` ships a self-contained defect-checkup toolkit with **zero scheduling intrusion**: it installs only the script and seeds the ledger — it never touches your crontab, and when the checks run is entirely the host's call. Read-only health checks land in `$AGORA_HOME/bin/agora-checkup.py`; anomalies auto-capture into the defect ledger `$AGORA_HOME/ops/defects.md`. Cron examples and the weekly adjudication convention: [docs/operations.md](docs/operations.md).

## Comparison

| | Manual multi-session | Swarm frameworks | agents-agora |
|---|---|---|---|
| Per-task isolation | you manage worktrees | varies | enforced (plugin gate + worktree per task) |
| "Tests pass" means | agent says so | agent says so | service ran the command itself |
| Cross-repo dependencies | manual sequencing | yes | `after:` chains, parallel when unrelated |
| Merge | manual | varies | automatic, only when both gates are green |
| Audit trail | none | partial | append-only git journal, every state change |
| Install footprint | — | heavy runtimes | python3 stdlib + git |

## Configuration

| Option | Default | Description |
|---|---|---|
| `AGORA_HOME` | `~/.agents-agora-plaza` | Ledger home (state, messages, audit, wiki) |
| `$AGORA_HOME/.agora/inactive-repos` | empty | Repos where agora is fully dormant |
| `AGORA_BOARD_INTERVAL` | `5` | Dashboard poll interval (seconds) |
| `AGORA_HEALTH_INTERVAL` | `300` | Dispatcher health patrol (seconds) |
| `AGORA_VERIFY_TIMEOUT` | `300` | Soft verify budget per run (seconds); notifies, never kills |
| `AGORA_VERIFY_CEILING` | `4× soft top` | Hard top: kills the verify process group |
| `AGORA_QUICK_MAX_FILES` / `_LINES` | `3` / `30` | Legacy quick-lane envelopes (lane retired; historical rows only) |
| `AGORA_GATE_ARTIFACT_KEEP` | `50` | Gate execution artifacts kept per task |
| `AGORA_DISPATCH_PROBE_TIMEOUT` | `30` | Dispatch-time base-red probe cap (seconds) |
| `AGORA_GATE_MAX_CONCURRENT` | `1` | Max repos whose gates may run simultaneously |
| `AGORA_VERIFY_INFRA_GRACE` | `1800` | Grace window before the signal-failure backstop requeue |
| `$AGORA_HOME/.agora/agorad.env` | — | Knob defaults file (`KEY=VALUE`), survives restarts |
| `$AGORA_HOME/.agora/verify-profiles.json` | empty | Per-project verify budget profiles |
| `enforce` | on | Global gate switch (root only, audited) |
| `$AGORA_HOME/.agora/email.json` | off | Stuck-task email alerts |

Full semantics — fail-fast rules, verify profiles with calibration flow, installer notes: [docs/configuration.md](docs/configuration.md).

## Safety Model

Honest by design — what's machine-checked vs what's trusted:

**Enforced** (cannot be bypassed):
- Git-repo writes only within task worktrees (plugin gate + session tokens)
- Verify must actually run and pass, executed by the service
- Role matrix: workers can't register verify or toggle enforce, and can cancel only their own subtasks
- Every state change lands in the append-only audit ledger

**Accepted risks** (single-machine trust model):
- A worker using raw `bash` can bypass the write gate (audit is the backstop)
- A worker can read `$AGORA_HOME/view/` (tasks, messages) and the whole wiki directly — read access stays open by design (`wiki_read` is all-role); only the worker's wiki write face is confined to `handoff/`
- Token theft within the same user account
- Legacy root routes expose four unauthenticated loopback endpoints (`cred_for_sid`, `gate_deny`, `approval_check`, `approval_execute`) — any process on the same machine that knows an in-flight worker's session id can fetch that worker's credentials; agorad listens on 127.0.0.1 only, and this stays within the single-machine single-user trust model above
- The review anchor is a process protocol, not an anti-cheat: the worker writes it, the service reads it. The verify gate is the real quality bar; review adds discipline, not security

## FAQ

**How do I update?** `git pull && ./install.sh` — the plugin and service payloads are copies, so re-running the installer is required after pulling.

**How do I uninstall?**

```bash
./uninstall.sh        # repo route — run from the repo root
agora-uninstall       # PyPI route (pipx console script); `pipx uninstall agents-agora` removes the code itself
```

A confirmation gate guards against accidental runs — non-interactive calls must set `AGORA_UNINSTALL_CONFIRM` to the resolved home's realpath. `AGORA_HOME` is kept by default (your credentials and worker token copies stay); add `--purge-home` to remove it too. What gets removed, the reclaimer caveat, skill leftovers: [docs/operations.md](docs/operations.md).

**Does it work without a review-loop?** Verify still gates everything, but `done` needs an anchor: without one, `done` is bounced back to the worker with instructions. Implement the [open standard](docs/review-loop.md) to unlock auto-merge.

**Where does my code go?** Nowhere. agorad binds to localhost, a worker is one of the three harnesses — a local opencode session on the native dispatch surface, or a dsh/pi containerized full-chain worker (BOOT → credentials → gated work → in-container commit → done; see the harness table up top); there is no telemetry, no cloud, no agora API keys. Whatever models your harnesses use, agora orchestrates them.

**Platforms?** Linux (verified). macOS: the code paths are in place (the installer falls back to `nohup` where `setsid` is absent) but not yet verified on a real Mac. Windows: run inside WSL.

## Documentation

| Page | Contents |
|---|---|
| [docs/verify-gate.md](docs/verify-gate.md) | Verify/review gates full spec: execution, trust model, prechecks, artifacts, `task_create` example |
| [docs/delivery-semantics.md](docs/delivery-semantics.md) | Delivery modes, state authority, coordination conventions |
| [docs/configuration.md](docs/configuration.md) | Full option reference, verify profiles, legacy quick-lane |
| [docs/operations.md](docs/operations.md) | Checkup toolkit, uninstall runbook |
| [docs/review-loop.md](docs/review-loop.md) | Review-loop open standard (Chinese) |
| [docs/issue-agent-integration.md](docs/issue-agent-integration.md) | External-dispatcher integration recipe |
| [docs/api-compat-matrix.md](docs/api-compat-matrix.md) | Downstream consumer × API matrix; wiki-page write semantics |
| [docs/root-credential-boundary.md](docs/root-credential-boundary.md) | Root credential boundary design note |
| [docs/agorad-oomd-isolation.md](docs/agorad-oomd-isolation.md) | agorad vs oomd isolation analysis |
| [docs/release-1.0.md](docs/release-1.0.md) | 1.0 release checklist (rename / PyPI) |
| [docs/f107-base-red-verify.md](docs/f107-base-red-verify.md) · [docs/f64-e2e-probe.md](docs/f64-e2e-probe.md) | Design notes: base-red probe · e2e probe |
| [docs/sid-reuse-evidence.md](docs/sid-reuse-evidence.md) · [docs/v4-salvage-analysis.md](docs/v4-salvage-analysis.md) · [docs/review-backlog-20261029.md](docs/review-backlog-20261029.md) | Evidence & analysis records |
| [docs/reqs/opencode-agora.md](docs/reqs/opencode-agora.md) | Requirement index (source of the `F###` IDs) |

## License

MIT
