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

```text
You:    "Fix the login bug in repoB. Run pytest -q, merge when green."
agora:   └─ spawns a worker in an isolated git worktree
             worker fixes → service runs pytest itself → review green → ff-only merge
You:    "How's it going?"   →   board: ✅ merged
```

Ledger stack: agorad runs the v3 git-only backend — an append-only git journal (`state/journal.git`) is the single authority, with a derived flat view (`$AGORA_HOME/view/`) for humans and scripts; there is no JSONL or SQLite ledger. Upgrading from the v2-era stack starts a fresh `AGORA_HOME` (no data migration by design — the `v2-final` tag in the repo history preserves the old differential baseline).

The difference in one line: **the LLM holds the steering wheel; the machine holds the brakes.** Orchestration — what to run, in what order, when to replan — stays in your conversation, so mid-flight intent (*"now apply the same fix to repoB and repoC"*) becomes a new schedule on the spot. And agents don't grade their own homework here: the verify command runs under the service, not the worker — green means the tests actually passed on the exact commit being merged.

> **Super Agent pillars**: this repo is the dispatch pillar (Router). The other two: [silicon-memory](https://github.com/guangbin79/silicon-memory) (memory/state separation) and [coding-gates](https://github.com/guangbin79/coding-gates) (quality supervision gates). Together they form the super agent implementation.

![Super Agent pillars architecture](docs/img/super-agent-pillars.png)

## Quick Start

Prerequisites: [opencode](https://opencode.ai) v2 (`curl -fsSL https://opencode.ai/v2/install | bash`), `git`, `python3` ≥ 3.10 (stdlib only — zero pip dependencies). Dispatching dsh/pi harness tasks additionally needs docker plus the worker image (built from `dsh-shim/` / `pi-shim/`).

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

## Where It Sits

| | LLM-led orchestration | Machine-run quality gate |
|---|:---:|:---:|
| Task-graph orchestrators (plan once, execute a static graph) | ✗ | ✓ |
| Agent-swarm frameworks | ✓ | ✗ (agents self-report) |
| **agents-agora** | ✓ | ✓ |

Orchestration needs the model's flexibility — real intent surfaces mid-conversation, not in an upfront plan. Merge quality must not trust the agent — it has to run where the agent can't fake it. Most projects take one side; agora is built on the bet that you need both.

Making your session an orchestrator isn't unique — subagent trees do that too. The unique part, on an open-source and model-neutral stack, is the **control plane that keeps the orchestrator honest**: verify gate, role-separated credentials, and append-only audit running as an independent service the agent cannot rewrite. Native tools may absorb this tomorrow; today the gap is real.

Two capabilities this control plane buys in practice:

- **Single repo: enforced worktree writes.** Every agent edit is forced into the task's own worktree by the plugin gate + session tokens — your main checkout is never touched. Convention becomes mechanism.
- **Multiple repos: one root agent, sibling repos.** A single session at the parent directory orchestrates cross-repo chains with `after:` — the downstream task sees the upstream repo's merged result through the `../` sibling layout, while unrelated repos run in parallel.

**Honest trade-offs** (the same reasons you might not want this):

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
| `agorad/` | The kernel: Python stdlib service holding state authority (append-only git journal `state/journal.git` + derived `view/`), the verify/merge gates, message routing, crash recovery, audit. Inside: `verify_hygiene.py` = F99/F123 command prechecks, `gitstore.py` = journal engine, `gateverify.py`/`gatedelivery.py` = gate bodies, `serverv3.py` = HTTP/MCP face. |
| `agora-plugin/` | opencode session plugin: write gate + credential bootstrap — every worker edit is pinned to its task worktree. |
| `dsh-shim/` / `pi-shim/` | Containerized worker harnesses (docker): BOOT → credentials → gated work → in-container commit → done. |
| `agora_mcp.py`, `skills/`, `board_tui.py` | What the main session touches: the MCP tool surface, dispatch skills, the standalone board. |

**Trust model — a single-machine kernel.** Same user, same machine: the assumption docker's single-host engine makes. The boundaries (write gate, session tokens, localhost-only bind) stop agent hallucination and accidents, not malicious processes — the [Safety Model](#safety-model) states accepted risks as-is. The kernel already keeps the semantics that matter for a later multi-node extension (the way docker's engine preceded swarm): a replicable append-only journal as authority, role-separated credentials (root / dispatcher / worker), the `external_branch` + `awaiting_external` delivery handshake, repo-level delivery locks for concurrent instances. Node sync, cross-node credentials and node discovery are not written yet — an unwritten layer, not an architectural defect.

**Reading the IDs.** `F###` numbers throughout (F99, F107, F305, …) are requirement IDs from [`docs/reqs/`](docs/reqs) (index: `docs/reqs/opencode-agora.md`; server-issued via `execution.req_id`). They are traceability markers, not design vocabulary — skip them on first read.

After install, your session gains three skills (agora-dispatch / agora-dispatch-gate / agora-ops) and 22 MCP tools. There is no background planner: the model you talk to **is** the orchestrator — task creation, `after:` chains, cancels, escalation replies are all model decisions from conversation context. agorad stays the state authority: verify executor, merge gate, message router, audit ledger.

Wiki pages under `$AGORA_HOME/wiki/` (everything outside the service-owned `tasks/` prefix) are writable through `wiki_write`/`wiki_read`. The default write is a full-page overwrite; `mode: "append"` is a server-side atomic append (read-concat-write inside the storage write lock, a missing trailing newline is added first), and `wiki_read` returns the page text plus its `hash` (sha256) — pass that back as `expected_hash` for a compare-and-swap guard: on mismatch the write is rejected with 409 and the current hash, page untouched (F180). Client-side read-modify-write races (the F106 incident shape) are closed on the server side. The `wiki_write` path is wiki-root-relative — never prefix it with `wiki/` (such writes are rejected; a prefixed path would nest into `wiki/wiki/`, F219).

## Two Quality Gates

### Verify gate — the non-negotiable one

The verify command is registered at task creation (`task_create(verify.cmd="pytest -q")`, or `verify.verify_pending: true` to defer). Worker-uplinked verify proposals (post kind=verify) pass a mechanical preflight before they are even persisted — the F99 hygiene rules (static checks + /bin/sh -n syntax) run transport-side and a dirty proposal is bounced straight back to the worker, never reaching the dispatcher (F175).

**In-gate execution.** The **service runs it in the task worktree**, then trial-merges into a detached integration worktree and runs it again — the integration run carries `AGORA_INTEGRATION_BASE` = this round's integration baseline (managed local tip / external base / legacy baseline head, whichever applies) injected as an `export` prefix that binds the whole command chain, with the baseline also recorded in the artifact metadata (`extra.integration_base`); the task-environment run and the base-red probe get no such injection (F123). Only two green runs advance the target branch; integration failures and test side effects never touch your main checkout. Before the task-environment run, a base-red probe (F107) runs the same command once in a detached worktree at the task's start base: red there proves the command can tell the task's work from the baseline (a FAIL_TO_PASS discipline); green-with-no-exemption is a hard reject back to the worker — switch to a discriminating command, or have the dispatcher exempt the task at creation (`verify.verify_base_exempt: true`; workers cannot self-exempt). The probe runs once per task: its result is cached on the task row (keyed by command + base) and survives reopens; a probe command that dies at base (exit 126/127, missing file — the canonical "task creates its own test script" shape) counts as red and passes, with a genuinely dead command still caught by the task-environment run's dead-command classification; a probe that hits the hard ceiling parks the task in `done` and routes to the dispatcher — no worker bounce, no fail-streak. Since F305 the same probe also fires at dispatch time: `task_dispatch` trial-runs the verify command once on the freshly built env (a clean base tree) before the worker badge is signed, capped by `AGORA_DISPATCH_PROBE_TIMEOUT` (default 30s) — red caches the probe and dispatch proceeds; green (non-discriminating) rejects the dispatch outright (task stays todo, env reclaimed), so swap the verify command or exempt the task at creation right there instead of bouncing the worker after the work is done. Fresh checkouts come pre-seeded: submodules recorded in the target commit are populated from the local main checkout — no network, no credentials; pins the reference lacks are skipped and reported, never fetched. git-lfs-tracked files are materialized from the shared local LFS object store the same way (a pointer-only file is the symptom of a missing local object, which is reported, never fetched). A successful merge is the delivery itself — local authority: the service never pushes `origin` and never deletes remote task branches; syncing origin and cleaning up remote branches is the dispatcher's own job (F109, zero network). One hard requirement: your main checkout must be clean (no uncommitted or untracked changes) before the final push, otherwise the task reopens with a cleanup hint. The gate first idempotently writes the `$AGORA_HOME/.agora/ignore.roster` roster (one gitignore pattern per line) into the repo's `.git/info/exclude`; rostered paths don't count as untracked dirt. Root-level untracked hidden directories are auto-exempted: when every blocker is an untracked dot-directory at the repo root (`?? .dir/`), the gate appends those directories to the roster, re-applies it, retries the clean check in the same run, and lists them in the merged notification; mixed dirt (tracked changes, non-hidden paths, nested new files) still reopens unchanged. Each run has two caps: a soft top (300 seconds by default) that only pings the dispatcher once — still running, no action needed — and a hard top (4× soft by default) that kills the process group. A hard-top kill (rc=124) routes to the dispatcher with the output tail: no worker retry loop, no fail streak, the task stays in done. Red = the worker gets the output and retries. Three consecutive failures = blocked + escalation ping. The worker cannot skip it, fake it, or report results itself. The gate is pooled per repository (F112): same-repo tasks serialize (the delivery lock was already repo-scoped), cross-repo tasks run gates in parallel — one repo's long verify no longer stalls every other lane. On top of the lanes, every gate run holds a cross-process resource lock (F116): a per-repo lock stored in the repo's git common dir (mutual exclusion across agorad instances and any other flock-honoring gate/checker process on the same repo; the kernel releases it if the holder crashes) plus a host-wide slot gate under `$AGORA_HOME` that caps how many different repos run gates at once (`AGORA_GATE_MAX_CONCURRENT`, a positive integer, default 1; bad values fail fast at startup; same-repo concurrency stays fixed at 1 — the knob only widens cross-repo parallelism). Queueing tasks stay `done`, surface `gate_resource.waiting` on the task row and board full view, and emit `gate_resource_wait/acquire/release` events; time spent queueing never counts against verify budgets or the gate watchdog — the budget starts when the lock is granted. Optional gate review (F114): `task_create(verify.review_cmd=...)` registers a review command (dispatcher/root only, same hygiene gate as `verify.cmd`); after verify goes green the service runs it in the env itself (injecting `AGORA_REVIEW_BASE` = the task's start base via an `export` prefix that binds the whole command chain — F123; a `VAR=x cmd` prefix assignment would only bind the first command of a `cd x && pytest` chain) — a non-zero exit bounces back to the worker on an independent streak (`review_fail_streak`; three disagreements block for human adjudication of code-vs-reviewer). While registered, the worker-side anchor declaration is skipped entirely — the review "green" becomes a service record instead of a worker claim.

**Registration-time prechecks, in detail.** Command hygiene is checked statically at registration (F99): the command text is lexed without execution — an absolute `cd`/`pushd`, or an absolute path (including `$HOME`/`~` expansion) landing inside the repo outside dependency dirs (`venv/`, `node_modules/`, …) in a bare token or `VAR=` assignment, is rejected with a fix hint; `--flag=<absolute-path>` option-value forms are not detected, so keep option values relative too. Paths under `~/.config` and friends only warn. Relative paths, absolute toolchains outside the repo, cross-repo references and dependency dirs pass. Commands already registered before the gate run unchanged — `doctor` audits them read-only (`verify_hygiene_findings`) instead of rewriting history. Registration also pre-checks shell syntax (F123): the command text is parsed by `/bin/sh -n -c` — never executed, same dialect as the production runner (`shell=True`) and the sole syntax authority — so legal `&&`/`||`/`|`/`;`, relative `cd` and multi-line commands pass, while unclosed quotes or `if/then/fi` structural errors are rejected before anything is written (no task-row mutation, no fail streak); a heredoc implicitly terminated by EOF passes exactly as it executes in production, and if the prechecker itself is unavailable (`/bin/sh` missing, timeout) registration fails closed instead of passing silently. The same mechanical precheck guards the registration surface itself (F294): explicit `verify.cmd` and `review_cmd` at `task_create` and verify commands registered via `task_update` all pass F99/F123 at registration time — any blocking finding rejects the registration outright (`invalid_argument`, audited as `verify_hygiene_rejected`, zero side effects).

**Artifacts & failure classification.** Every gate execution (base probe, verify, gate review, integration verify) persists its full untruncated output plus metadata as an artifact under `$AGORA_HOME/state/gate-artifacts/<task>/<timestamp>-<phase>-<seq>/` (F122): `output.log` holds the complete combined stdout+stderr, `meta.json` the phase, command, rc, duration, byte count and failure kind; the task row carries the latest artifact as `gate_artifact`, every write emits a `gate_artifact_written` event, and failure notifications append an `artifact=<path>` line pointing at the evidence. Artifacts are pruned per task to the newest `AGORA_GATE_ARTIFACT_KEEP` (a positive integer, default 50; bad values fail fast at startup), stored `0700`/`0600`. Failures are mechanically classified: `content_failed` (real red — quality streak as before), `overrun` (rc=124 hard-top kill) and `command_dead` (exit 126/127, or exit 2 with a missing-file message) keep their existing park-in-done, route-to-dispatcher, no-streak semantics; **signal** deaths (negative rc from subprocess, or rc 129–165 — SIGKILL/SIGSEGV/SIGABRT, the concurrent oomd shape) are mechanical/infrastructure failures, not quality failures: the task parks in `done`, the fail streak is untouched, the dispatcher is woken via the `verify-infra` escalation channel, and the worker only gets a wait note. A parked signal failure arms a grace timer (`AGORA_VERIFY_INFRA_GRACE`, default 1800 seconds; bad values fail fast at startup): if the dispatcher takes no action before it expires — no reverify/dispatch/cancel, no worker heartbeat, no new gate entry — the service itself requeues the task through the gate exactly once (audit `verify_infra_backstop`, actor=health; `awaiting_external` tasks never trigger it), and a second signal failure after that backstop requeue blocks the task for good (`blocked_reason=verify_infra_backstop_exhausted`); any owner action inside the window cancels the timer. `runner_exception` (the executor itself raised) is recorded as an artifact and follows the existing in-gate exception path — never disguised as a content failure. Notifications are built for truncation (F125): any long or failure-marked injection leads with stable reference lines — `home=` / `msg=state/messages/<id>.md` / `page=wiki/tasks/<tid>.md` / `artifact=` (when one exists) — right after the `[agora]` header and before any body text, so pointers to the full content survive even when the outer display clips the tail; process-note digests head with `home`/`msgs_dir`/`ids` followed by `#<id>`-prefixed 120-char summaries; message bodies and `check_mail` output stay byte-identical, and short acks carry no reference noise. The task page carries a status projection section (`gate_resource` / `gate_artifact` with `path=`/`output=` relative to `$AGORA_HOME`), and the board root list shows `art:<phase>:<rc>` in the note column (escalate > wait > artifact priority).

Task creation takes the v3 nested body only — flat legacy fields (`verify_cmd`, `target_branch`, …) are rejected. A complete example (group.key paths per `agorad/contracts.py`):

```json
agora-task-create-example
{
  "goal": "Add an install.sh smoke test; commit with trailer Req: F261",
  "title": "install.sh smoke test",
  "group": "release-train",
  "execution": {
    "project_dir": "/home/me/repos/opencode-agora",
    "model": "zai-coding-plan/glm-5.3-flash",
    "req_id": "F261",
    "quick": false
  },
  "verify": {
    "cmd": "python3 -m pytest tests/test_install.py -q",
    "timeout": 600
  },
  "delivery": {
    "target_branch": "feature/install-smoke"
  }
}
```

### Review gate — an open standard, bring your own reviewer

The contract is one anchor file:

- The last-reviewed anchor is checked at `done` — missing, stale, not green, or a chain-root (`.review-base`) that differs from the task's start base (F111) rejects `done` back to the worker — and **re-checked immediately before merge** (closes the "reviewed, then sneaked a commit" window; a failed re-check auto-reopens the task, it never parks). A done with zero new commits over the target is rejected the same way — unless it is a valid delivery already landed there (env HEAD advanced past the task's start base, or the previously accepted commit is reachable on the target); a true zero-work done (HEAD still at the start base) is rejected — the worker reports no-op via post(kind=question) with a no-op: first line and the service auto-archives it (zero-commit check + prefix match, programmatic cancel, declaration kept on record for appeal — F174). Out-of-band (read-only) tasks are the exception (F306): they close via post(kind=done) with the deliverable reference in the body — the no-op lane does not apply to them, and a no-op declaration from a read-only task is forwarded to the dispatcher with a process hint instead of auto-cancel.
- Anchor green + verify green = automatic ff-only merge — a behind task branch is rebased onto the target in-gate first (clean sync self-heals; only sync conflicts reopen).
- Phantom-merge guards — `merged` is booked only when the target branch actually contains the delivered commit: an empty rebase (no new commits on the env boot branch) or an idempotent-ff false success reopens the task instead of silently losing the delivery.
- No `.review-loop/` directory? `done` is rejected with instructions to add one — auto-merge requires both gates. Autonomy is earned, not assumed.

Any reviewer fits — OpenCodeReview, CodeRabbit, a human checklist — agora only reads the anchor. A minimal reviewer is ~10 lines:

```bash
#!/usr/bin/env bash
# review-loop.sh <worktree> <target_branch> — run after each commit; exit non-zero if not green
set -euo pipefail
cd "$1"
base=$(git merge-base HEAD "${2:?}"); sha=$(git rev-parse HEAD)
findings=$(your_reviewer "$(git diff "$base"..HEAD)")   # OCR / CodeRabbit / human list
printf '%s\n' "$findings" | grep -qiE 'blocker|high' && { printf '%s\n' "$findings"; exit 1; }
mkdir -p .review-loop && printf '%s\n' "$sha" > .review-loop/.last-reviewed
[ -s .review-loop/.review-base ] || printf '%s\n' "$base" > .review-loop/.review-base  # F111：链根（首轮起点，续轮沿旧）
```

Full spec — contract details, worker protocol, threat model, idle auto-trigger design notes: [docs/review-loop.md](docs/review-loop.md) (Chinese).

## Delivery Semantics

Where your commits land depends on the delivery mode and where authority lives. Every task row carries a machine-readable `delivery` projection (`mode/status/commit/base/attempt/local_status/error`).

- **Managed tasks (the default) — local authority, CAS ff-only (F108; zero network as of F109).** The pinned local branch tip is the authority: the env is based on the local tip (no fetch even with `origin` present); the gate integrates at that tip, replays with an in-gate detached rebase when needed, re-verifies, then advances the local branch via compare-and-swap fast-forward under the repo-level delivery lock — it never pushes `origin` and never deletes remote task branches; syncing origin is the dispatcher's own job. A clean non-ff (someone else advanced the local branch) or a lock timeout consumes one of **at most three total attempts**; exhaustion is a delivery failure (`retry_exhausted`). Content conflicts on rebase and dirty/occupied targets are terminal delivery failures too (`local_target_dirty`/`local_target_busy`): the task goes `blocked` with `delivery.status=failed` and a machine-readable error, the authoritative target stays untouched, the worker is not bounced, and fail-streak is not counted — delivery failure is not a quality verdict. Startup recovery converges crash leftovers (probes are local-only, zero network); a failed delivery never auto-retries (redispatch resets the projection).
- **`external_branch` tasks — external dispatcher authority.** For externally managed dev branches, agora never pushes `origin` and never merges the default branch: the gate verifies privately on the pinned branch, then parks the task at `done` + `awaiting_external` (commit/base/attempt recorded, env and credentials kept). The external dispatcher acknowledges via `task_deliver`: `delivered` closes the task, `non_ff` with the fresh external tip first gets a local ancestry precheck (F110 — requeue-and-reverify abolished): not an ancestor of the handoff means an immediate `failed/diverged` terminal state (no gate queue, no wasted integration verify; already an ancestor is a protocol contradiction rejected with zero mutation; an unresolvable base yields `external_base`) — a real external fork is handled by redispatching with a fresh env at the new tip or by humans, `failed` blocks with a machine-readable error. An acknowledgement carrying a stale handoff commit is rejected with zero state mutation.
- **Delivery terminal-state watch (F110).** External handoffs record `handoff_at`: an `awaiting_external` stay beyond the age threshold (30 min by default) escalates to the dispatcher through health (notification channel plus optional email, with repeat backoff). Managed deliveries record `delivered_at`: merged notifications add “origin not synced, please push yourself” when `ahead>0`, and health reminds again when delivery stays unpublished past the age threshold (1 h by default) — merged is not pushed; origin sync belongs to the dispatcher. Patch equivalence is two-layer (F121): a delivery counts as published when the commit's whole patch-id is in the origin window, or — failing that — when every hunk of the delivered patch is (split/mixed publishing across window commits reconciled at hunk level); hunk sets come from the window only, coverage must be total, and file paths are part of the hash, so identical hunks in unrelated files never match.
- **Multi-instance safety.** Several agora instances may work the same repository: each owns its task worktrees (instance-stamped names; cleanup deregisters by exact path and never removes another instance's registered worktree), and the repo-level delivery lock serializes final advances, so concurrent deliveries produce a linear first-parent history. End-to-end proof: `python3 tests/e2e/multi_instance_delivery.py` (two real service instances, nine scenarios). **Mixing old (pre-F96) and new agora instances on the same repository is not allowed** — every same-repo writer must be upgraded to the lock/instance protocol.

Repos managed by an external dispatcher (issue-agent / adapter protocols that only land `issue/<iid>-fix` and never touch `master`): the integration recipe is [docs/issue-agent-integration.md](docs/issue-agent-integration.md).

Deployment note: the plugin and service payloads are copies — after upgrading the agora repo you must rerun `./install.sh` **and restart the service**, or the running daemon keeps the old delivery code.

## Highlights

- **Verified autonomy** — auto-merge only after service-run tests pass and the review anchor is green, with the anchor re-verified at merge time
- **Enforced isolation** — plugin-level gate blocks git-repo writes without task credentials; workers can't touch your main checkout.
- **Cross-repo and nested orchestration** — `after:` dependency chains; workers can create and manage their own subtasks, and a parent can finish only after child results return; hard limits on nesting (3) and concurrency (6); leaf workers cannot dispatch subtasks (F41)
- **Controlled waiting on running tasks** — division of labor with `after:`: `after` expresses dependencies at creation time (blocks dispatch), while `task_wait(task, wait_on)` registers a controlled wait on an already-running task that has discovered it depends on a later task's merged result (F124). The task stays `running` with a `waiting_on` field — no new lifecycle state; dispatcher/root only (workers ask via `post(kind=question)`); the dependency must exist, differ from the task, and not form a cycle with existing `after`/`waiting_on` edges; registering against an already-terminal dependency resolves immediately. While waiting, health stall judgment is suspended (no stalled escalation, no self-check nudge, not a stale/doctor candidate — waiting time never fakes `last_seen`); once the dependency reaches `merged`/`closed`/`cancelled`/`blocked`, the health tick clears the wait, audits `wait_resolved`, and notifies both the worker (success → continue; cancelled/blocked → needs adjudication) and the dispatcher; `task_wait(task, wait_on=null)` clears manually for human recovery
- **Role-separated credentials** — root / dispatcher / worker session tokens; workers can cancel only the subtasks they created themselves, and can never register verify — never manage parents or other tasks, and cannot read the board through the tool surface (direct `$AGORA_HOME/view/` reads are not gated — see Safety Model)
- **Root token is daemon-bound** — issuance targets the daemon identity (`sid="root"`), never a client session sid, and root calls carrying `X-Agora-Sid` never rebind the token: the header only serves as the per-call attribution identity (task attribution records the real caller sid, chain edges judge by the recorded value) and triggers renumber healing; there is no live-session binding surface and no startup migration
- **Crash recovery** — `kill -9` the service at any moment; append-only state + worker re-injection with the same credentials on restart
- **Real-time accountability** — escalation pings to the main session, append-only git-journal audit for every state change, health patrol for dead dispatchers
- **Same-repo peer coordination** — repo_board exposes in-flight tasks in the same repo plus typed peer notes (claim / dead-end / confirm) with claim-collision receipts — parallel workers coordinate through the ledger without reading each other context (F172/F173)
- **PR-workflow friendly** — `task_create(delivery.target_branch="feature/x")` merges into a feature branch instead of main
- **Server-side req numbering** — `task_create(execution.req_id="F34")` registers and de-duplicates feature numbers (seeded from `docs/reqs/`, duplicate issuance rejected). Server allocation is the authoritative number source; workers take the number from the task page. Bypassing is not prevented — a convention, not a gate. The generated index (`docs/reqs/opencode-agora.md`) is regenerated server-side by the verify gate (F224) — workers only drop `entries/F###.md`, never touch the index; the gate resolves index collisions by regen union and normalizes the final state before delivery.
- **Quick micro-tasks retired (F306)** — `task_create(execution.quick=true)` is rejected at creation (`invalid_argument`): merge same-kind small changes into one ordinary dispatched task instead. Retirement evidence: the lane was used once in 443 tasks — the "unique most-frequent command among ≥2 merged tasks" resolution was structurally unsatisfiable (14 of 16 repos have a max verify.cmd repeat count of 1), and the F107 base-red probe plus F294 hygiene gate push every task toward a unique verify command anyway. Legacy quick rows keep their in-gate envelope measurement and base-probe exemption
- **Lightweight** — Python stdlib service, zero pip dependencies, localhost only, no telemetry

## Built-in checkup tooling (zero schedule intrusion)

`install.sh` ships a self-contained defect-checkup toolkit with **zero scheduling intrusion**: it installs only the script and seeds the ledger — it never touches your crontab, and when the checks run is entirely the host's call.

- `$AGORA_HOME/bin/agora-checkup.py` — read-only health check: daemon liveness, stale in-flight/done tasks, journal bloat, deploy drift. A normal run appends one `ok` line to `$AGORA_HOME/checkup.log`; anomalies add log detail, an email via `$AGORA_HOME/.agora/mail-bridge.sh` (a missing bridge degrades to a log line, no crash), and auto-capture into the defect ledger. `--weekly` aggregates this week's anomaly entries plus the ledger's pending「自动捕获」rows into one report email (“本周无新增” = nothing new this week).
- `$AGORA_HOME/ops/defects.md` — the defect ledger, seeded only when absent (existing content never overwritten). Lifecycle: discover (checkup) → record (this page) → weekly adjudication → fix (dispatch gate) → close (status column).

**Scheduling handoff (host-owned)** — the recommended shape is the host's dotfiles cron-dispatch slots; a bare crontab is the equivalent (the script resolves AGORA_HOME itself via env → `~/.agora-home` pointer → default, so cron environments need no export):

```cron
# dotfiles cron-dispatch slots: daily 08:30 checkup; Monday 09:15 feeds weekly adjudication
# bare crontab equivalent (path = default install location; point at your $AGORA_HOME/bin/agora-checkup.py):
30 8 * * * /usr/bin/python3 $HOME/.agents-agora-plaza/bin/agora-checkup.py
15 9 * * 1 /usr/bin/python3 $HOME/.agents-agora-plaza/bin/agora-checkup.py --weekly
```

**Weekly adjudication convention** — hang a weekly prompt on the host agent: read `$AGORA_HOME/ops/defects.md`, adjudicate each「自动捕获」row (fix / defer / accept), move adjudicated rows into the 账目 table with the 状态 column updated, and delete them from「自动捕获」.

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
|--------|---------|-------------|
| `AGORA_HOME` | `~/.agents-agora-plaza` | Ledger home (state, messages, audit, wiki) |
| `$AGORA_HOME/.agora/inactive-repos` | empty | Repos where agora is fully dormant (one path per line) |
| `AGORA_BOARD_INTERVAL` | `5` | Dashboard poll interval (seconds) |
| `AGORA_HEALTH_INTERVAL` | `300` | Dispatcher health patrol (seconds) |
| `AGORA_VERIFY_TIMEOUT` | `300` | Soft top per task/integration verify run (seconds): notify the dispatcher on expiry, no kill |
| `AGORA_VERIFY_CEILING` | `4× soft top` | Hard top (seconds): expiry kills the verify process group; overrun routes to the dispatcher (no worker retry, task stays done) |
| `AGORA_QUICK_MAX_FILES` | `3` | Legacy quick-lane envelope (lane retired, F306 — kept for historical quick rows): cumulative changed-files cap, measured mechanically before verify; over the cap the task fails like a verify red |
| `AGORA_QUICK_MAX_LINES` | `30` | Legacy quick-lane envelope (lane retired, F306): cumulative added+deleted lines cap, same red path |
| `AGORA_GATE_ARTIFACT_KEEP` | `50` | Gate execution artifacts kept per task (newest N dirs under `$AGORA_HOME/state/gate-artifacts/<task>/`); positive integer, bad values fail fast |
| `AGORA_DISPATCH_PROBE_TIMEOUT` | `30` | Dispatch-time base-red probe cap in seconds (F305): at `task_dispatch` the just-built env (clean base tree) runs the verify command once before the worker badge is signed; red caches the probe and dispatch proceeds, green rejects the dispatch as non-discriminating (task stays todo, env reclaimed), timeout/error dispatches with an audit line. Skips mirror the in-gate probe: `verify_base_exempt`, verify unregistered, no `env_base`, or env already on disk (redispatch). Positive integer, bad values fail fast |
| `AGORA_GATE_MAX_CONCURRENT` | `1` | Gate parallelism knob (F112/F116): max number of different repos whose gate runs may proceed simultaneously — positive integer, bad values fail fast at startup; same-repo runs are always serialized (not configurable), the knob only widens cross-repo parallelism |
| `AGORA_VERIFY_INFRA_GRACE` | `1800` | Grace window (seconds) for a signal-failure task parked in `done` (F130): if the dispatcher takes no action before it expires, the service requeues it through the gate exactly once; a second signal failure after that backstop blocks the task. Positive number, bad values fail fast |
| `$AGORA_HOME/.agora/agorad.env` | — | Knob defaults file (`KEY=VALUE`, `#` comments); explicit process env takes precedence, survives daemon restarts |
| `$AGORA_HOME/.agora/verify-profiles.json` | empty | Per-project verify budget profiles (F126): `{"<absolute repo root>": {"timeout": seconds, "note": "optional, ≤200 chars"}}`; priority: explicit `verify.timeout` > profile > `AGORA_VERIFY_TIMEOUT`; invalid JSON/schema fails fast at startup (error names the path/key/field); takes effect on restart |
| `enforce` | on | Global gate switch (root only, audited) |
| `$AGORA_HOME/.agora/email.json` | off | Stuck-task email alerts (`{"to","command"}`) |

Note: `install.sh` seeds `AGORA_VERIFY_TIMEOUT=3600` into `$AGORA_HOME/.agora/agorad.env` — the code/README default is 300 (soft top notifies, never kills); the installer widens it because long-build repos measurably outgrow 300s.

Note on the 1.0 rename: the package is `agents-agora` and the default `AGORA_HOME` is `~/.agents-agora-plaza`. Installs made before the rename need no migration — discovery is env > `~/.agora-home` pointer (written by the installer) > default, so an existing pointer keeps winning; the optional move to the new default is in `docs/release-1.0.md`.

### Per-project verify budget profiles (F126)

The service-level `AGORA_VERIFY_TIMEOUT` is a global default — it cannot express "HXNativeApp check ASAN cold build takes 35-60 min while a light repo's pytest finishes in seconds". Profiles give each project repo its own default budget, so a long-check task no longer inherits the global budget when the dispatcher omits `verify.timeout`:

```json
{
  "/home/guangbin/Documents/HXAppPlatform/HXNativeApp": {
    "timeout": 5400,
    "note": "check ASAN --with-tests cold build 35-60min"
  }
}
```

- Priority: explicit task `timeout` > project profile > `AGORA_VERIFY_TIMEOUT` global default; the effective budget and its source (task/profile/default) are recorded on the task row and visible in task page/detail/board full_view/doctor; the Gate hard top stays 4× the effective budget (F51 semantics unchanged)
- Profiles are **server-side config**: workers and in-repo config cannot influence acceptance budgets; only new tasks are affected — existing tasks are never rewritten by later profile edits
- Keys are absolute repo roots (realpath-normalized; symlinks and trailing slashes are equivalent); duplicate keys after normalization, non-positive-integer timeouts, notes over 200 chars, or extra fields fail fast at startup
- Calibration flow (manual, from F122 gate artifacts): ① check recent task artifacts' `duration_s`; ② set the profile timeout to 1.5-2× the stable cold-build/verify duration; ③ edit `verify-profiles.json` and restart agorad to apply

## Safety Model

Honest by design — what's machine-checked vs what's trusted:

**Enforced** (cannot be bypassed):
- Git-repo writes only within task worktrees (plugin gate + session tokens)
- Verify must actually run and pass, executed by the service
- Role matrix: workers can't register verify or toggle enforce, and can cancel only their own subtasks
- Every state change lands in the append-only audit ledger

**Accepted risks** (single-machine trust model):
- A worker using raw `bash` can bypass the write gate (audit is the backstop)
- A worker can read `$AGORA_HOME/view/` (tasks, messages) and the whole wiki directly — read access stays open by design (`wiki_read` is all-role); only the worker's wiki write face is confined to `handoff/` (F264)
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

A confirmation gate guards against accidental runs — an accidental uninstall stops a live service, which is exactly why it exists. Non-interactive calls are refused before any action unless the environment variable `AGORA_UNINSTALL_CONFIRM` equals the realpath of the resolved home; the refusal prints the exact command to run (`AGORA_UNINSTALL_CONFIRM=<realpath> agora-uninstall`). Interactive runs prompt once: type the printed realpath verbatim to proceed. There are no path-based exemptions. The gate only prevents accidental triggers — it is not a security boundary against deliberate same-user actions. It stops the service and removes the systemd units, the MCP registration, the bin links, the plugin, the payload and the service metadata — after that, no path can bring the service back. `AGORA_HOME` is kept by default (your `root.token` credentials and `.agora/worker-home/` token copies stay); add `--purge-home` to remove it too — the home is re-discovered from the env/pointer/default chain, never a path you type. Uninstall does not reclaim task envs nor stop worker containers — that is the daemon reclaimer's job: let in-flight tasks reach a terminal state before uninstalling, and stop any leftover containers by hand. (Skills copied under `~/.config/opencode/skills/agora-*` are inert markdown playbooks — no execution surface, no revival path; delete them manually if you want them gone.)

**Does it work without a review-loop?** Verify still gates everything, but `done` needs an anchor: without one, `done` is bounced back to the worker with instructions. Implement the [open standard](docs/review-loop.md) to unlock auto-merge.

**Where does my code go?** Nowhere. agorad binds to localhost, a worker is one of the three harnesses — a local opencode session on the native dispatch surface, or a dsh/pi containerized full-chain worker (BOOT → credentials → gated work → in-container commit → done; see the harness table up top); there is no telemetry, no cloud, no agora API keys. Whatever models your harnesses use, agora orchestrates them.

**Platforms?** Linux (verified). macOS: the code paths are in place (the installer falls back to `nohup` where `setsid` is absent) but not yet verified on a real Mac. Windows: run inside WSL.

## License

MIT
