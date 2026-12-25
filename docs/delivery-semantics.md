# Delivery Semantics — where commits land and who holds authority

Reference behind the README's "Delivery Semantics" summary: the ledger that holds state authority, the per-mode delivery mechanics, and the coordination conventions workers and dispatchers rely on.

## State authority

Ledger stack: agorad runs the v3 git-only backend — an append-only git journal (`state/journal.git`) is the single authority, with a derived flat view (`$AGORA_HOME/view/`) for humans and scripts; there is no JSONL or SQLite ledger. Upgrading from the v2-era stack starts a fresh `AGORA_HOME` (no data migration by design — the `v2-final` tag in the repo history preserves the old differential baseline).

Where your commits land depends on the delivery mode and where authority lives. Every task row carries a machine-readable `delivery` projection (`mode/status/commit/base/attempt/local_status/error`).

## Managed tasks (the default) — local authority, CAS ff-only (F108; zero network as of F109)

The pinned local branch tip is the authority: the env is based on the local tip (no fetch even with `origin` present); the gate integrates at that tip, replays with an in-gate detached rebase when needed, re-verifies, then advances the local branch via compare-and-swap fast-forward under the repo-level delivery lock — it never pushes `origin` and never deletes remote task branches; syncing origin is the dispatcher's own job. A clean non-ff (someone else advanced the local branch) or a lock timeout consumes one of **at most three total attempts**; exhaustion is a delivery failure (`retry_exhausted`). Content conflicts on rebase and dirty/occupied targets are terminal delivery failures too (`local_target_dirty`/`local_target_busy`): the task goes `blocked` with `delivery.status=failed` and a machine-readable error, the authoritative target stays untouched, the worker is not bounced, and fail-streak is not counted — delivery failure is not a quality verdict. Startup recovery converges crash leftovers (probes are local-only, zero network); a failed delivery never auto-retries (redispatch resets the projection).

## `external_branch` tasks — external dispatcher authority

For externally managed dev branches, agora never pushes `origin` and never merges the default branch: the gate verifies privately on the pinned branch, then parks the task at `done` + `awaiting_external` (commit/base/attempt recorded, env and credentials kept). The external dispatcher acknowledges via `task_deliver`: `delivered` closes the task, `non_ff` with the fresh external tip first gets a local ancestry precheck (F110 — requeue-and-reverify abolished): not an ancestor of the handoff means an immediate `failed/diverged` terminal state (no gate queue, no wasted integration verify; already an ancestor is a protocol contradiction rejected with zero mutation; an unresolvable base yields `external_base`) — a real external fork is handled by redispatching with a fresh env at the new tip or by humans, `failed` blocks with a machine-readable error. An acknowledgement carrying a stale handoff commit is rejected with zero state mutation.

## Delivery terminal-state watch (F110)

External handoffs record `handoff_at`: an `awaiting_external` stay beyond the age threshold (30 min by default) escalates to the dispatcher through health (notification channel plus optional email, with repeat backoff). Managed deliveries record `delivered_at`: merged notifications add "origin not synced, please push yourself" when `ahead>0`, and health reminds again when delivery stays unpublished past the age threshold (1 h by default) — merged is not pushed; origin sync belongs to the dispatcher. Patch equivalence is two-layer (F121): a delivery counts as published when the commit's whole patch-id is in the origin window, or — failing that — when every hunk of the delivered patch is (split/mixed publishing across window commits reconciled at hunk level); hunk sets come from the window only, coverage must be total, and file paths are part of the hash, so identical hunks in unrelated files never match.

## Multi-instance safety

Several agora instances may work the same repository: each owns its task worktrees (instance-stamped names; cleanup deregisters by exact path and never removes another instance's registered worktree), and the repo-level delivery lock serializes final advances, so concurrent deliveries produce a linear first-parent history. End-to-end proof: `python3 tests/e2e/multi_instance_delivery.py` (two real service instances, nine scenarios). **Mixing old (pre-F96) and new agora instances on the same repository is not allowed** — every same-repo writer must be upgraded to the lock/instance protocol.

## Coordination & conventions

- **Controlled waiting on running tasks (F124).** Division of labor with `after:`: `after` expresses dependencies at creation time (blocks dispatch), while `task_wait(task, wait_on)` registers a controlled wait on an already-running task that has discovered it depends on a later task's merged result. The task stays `running` with a `waiting_on` field — no new lifecycle state; dispatcher/root only (workers ask via `post(kind=question)`); the dependency must exist, differ from the task, and not form a cycle with existing `after`/`waiting_on` edges; registering against an already-terminal dependency resolves immediately. While waiting, health stall judgment is suspended (no stalled escalation, no self-check nudge, not a stale/doctor candidate — waiting time never fakes `last_seen`); once the dependency reaches `merged`/`closed`/`cancelled`/`blocked`, the health tick clears the wait, audits `wait_resolved`, and notifies both the worker (success → continue; cancelled/blocked → needs adjudication) and the dispatcher; `task_wait(task, wait_on=null)` clears manually for human recovery.
- **Same-repo peer coordination (F172/F173).** `repo_board` exposes in-flight tasks in the same repo plus typed peer notes (claim / dead-end / confirm) with claim-collision receipts — parallel workers coordinate through the ledger without reading each other context.
- **Nesting limits (F41).** Workers can create and manage their own subtasks, and a parent can finish only after child results return; hard limits on nesting (3) and concurrency (6); leaf workers cannot dispatch subtasks.
- **Server-side req numbering (F224).** `task_create(execution.req_id="F34")` registers and de-duplicates feature numbers (seeded from `docs/reqs/`, duplicate issuance rejected). Server allocation is the authoritative number source; workers take the number from the task page. Bypassing is not prevented — a convention, not a gate. The generated index (`docs/reqs/opencode-agora.md`) is regenerated server-side by the verify gate — workers only drop `entries/F###.md`, never touch the index; the gate resolves index collisions by regen union and normalizes the final state before delivery.

## External dispatchers

Repos managed by an external dispatcher (issue-agent / adapter protocols that only land `issue/<iid>-fix` and never touch `master`): the integration recipe is [issue-agent-integration.md](issue-agent-integration.md).

Deployment note: the plugin and service payloads are copies — after upgrading the agora repo you must rerun `./install.sh` **and restart the service**, or the running daemon keeps the old delivery code.
