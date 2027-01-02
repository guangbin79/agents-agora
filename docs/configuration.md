# Configuration reference

Full reference behind the README's Configuration table: every knob's semantics and fail-fast rules, installer notes, per-project verify budget profiles, and the retired quick micro-task lane.

## Options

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
| `AGORA_QUOTA` | `6` | Per-pool concurrent task quota (F41/F45): max active tasks per dispatch pool; read after `agorad.env` loading at startup and passed to `TaskService` via `compose`. Integer in `[1,32]` — absent/empty keeps the default, out-of-range or non-integer fails fast at startup (no silent clamping) |
| `AGORA_VERIFY_INFRA_GRACE` | `1800` | Grace window (seconds) for a signal-failure task parked in `done` (F130): if the dispatcher takes no action before it expires, the service requeues it through the gate exactly once; a second signal failure after that backstop blocks the task. Positive number, bad values fail fast |
| `$AGORA_HOME/.agora/agorad.env` | — | Knob defaults file (`KEY=VALUE`, `#` comments); explicit process env takes precedence, survives daemon restarts |
| `$AGORA_HOME/.agora/verify-profiles.json` | empty | Per-project verify budget profiles (F126): `{"<absolute repo root>": {"timeout": seconds, "note": "optional, ≤200 chars"}}`; priority: explicit `verify.timeout` > profile > `AGORA_VERIFY_TIMEOUT`; invalid JSON/schema fails fast at startup (error names the path/key/field); takes effect on restart |
| `enforce` | on | Global gate switch (root only, audited) |
| `$AGORA_HOME/.agora/email.json` | off | Stuck-task email alerts (`{"to","command"}`) |

Note: `install.sh` seeds `AGORA_VERIFY_TIMEOUT=3600` into `$AGORA_HOME/.agora/agorad.env` — the code/README default is 300 (soft top notifies, never kills); the installer widens it because long-build repos measurably outgrow 300s.

Note on the 1.0 rename: the package is `agents-agora` and the default `AGORA_HOME` is `~/.agents-agora-plaza`. Installs made before the rename need no migration — discovery is env > `~/.agora-home` pointer (written by the installer) > default, so an existing pointer keeps winning; the optional move to the new default is in `docs/release-1.0.md`.

## Per-project verify budget profiles (F126)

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

## Legacy quick-lane (F306)

`task_create(execution.quick=true)` is rejected at creation (`invalid_argument`): merge same-kind small changes into one ordinary dispatched task instead. Retirement evidence: the lane was used once in 443 tasks — the "unique most-frequent command among ≥2 merged tasks" resolution was structurally unsatisfiable (14 of 16 repos have a max verify.cmd repeat count of 1), and the F107 base-red probe plus F294 hygiene gate push every task toward a unique verify command anyway. Legacy quick rows keep their in-gate envelope measurement and base-probe exemption.

Envelope knobs for those historical rows: `AGORA_QUICK_MAX_FILES` (default 3) — cumulative changed-files cap, measured mechanically before verify; `AGORA_QUICK_MAX_LINES` (default 30) — cumulative added+deleted lines cap. Over the cap the task fails like a verify red.
