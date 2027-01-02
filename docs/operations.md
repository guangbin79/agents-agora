# Operations — checkup toolkit & uninstall

Host-side operational surfaces: the defect-checkup toolkit that ships with the installer, and the uninstall runbook. Neither touches your repos' code; scheduling stays entirely host-owned.

## Built-in checkup tooling (zero schedule intrusion)

`install.sh` ships a self-contained defect-checkup toolkit with **zero scheduling intrusion**: it installs only the script and seeds the ledger — it never touches your crontab, and when the checks run is entirely the host's call.

- `$AGORA_HOME/bin/agora-checkup.py` — read-only health check: daemon liveness, stale in-flight/done tasks, journal bloat, deploy drift. A normal run appends one `ok` line to `$AGORA_HOME/checkup.log`; anomalies add log detail, an email via `$AGORA_HOME/.agora/mail-bridge.sh` (a missing bridge degrades to a log line, no crash), and auto-capture into the defect ledger. `--weekly` aggregates this week's anomaly entries plus the ledger's pending「自动捕获」rows into one report email (“本周无新增” = nothing new this week).
- `$AGORA_HOME/bin/agents_audit.py` — read-only AGENTS.md spec audit for monorepo subdirectories (broken refs via dual-base resolution, staleness vs directory commits >90d, coverage gaps at depth ≤3). `python3 agents_audit.py <repo_path> [--json]`; exit 0 = audit complete (findings in output), 2 = usage error / unreadable repo.
- `$AGORA_HOME/ops/defects.md` — the defect ledger, seeded only when absent (existing content never overwritten). Lifecycle: discover (checkup) → record (this page) → weekly adjudication → fix (dispatch gate) → close (status column).

**Scheduling handoff (host-owned)** — the recommended shape is the host's dotfiles cron-dispatch slots; a bare crontab is the equivalent (the script resolves AGORA_HOME itself via env → `~/.agora-home` pointer → default, so cron environments need no export):

```cron
# dotfiles cron-dispatch slots: daily 08:30 checkup; Monday 09:15 feeds weekly adjudication
# bare crontab equivalent (path = default install location; point at your $AGORA_HOME/bin/agora-checkup.py):
30 8 * * * /usr/bin/python3 $HOME/.agents-agora-plaza/bin/agora-checkup.py
15 9 * * 1 /usr/bin/python3 $HOME/.agents-agora-plaza/bin/agora-checkup.py --weekly
```

**Weekly adjudication convention** — hang a weekly prompt on the host agent: read `$AGORA_HOME/ops/defects.md`, adjudicate each「自动捕获」row (fix / defer / accept), move adjudicated rows into the 账目 table with the 状态 column updated, and delete them from「自动捕获」.

## Uninstall

```bash
./uninstall.sh        # repo route — run from the repo root
agora-uninstall       # PyPI route (pipx console script); `pipx uninstall agents-agora` removes the code itself
```

A confirmation gate guards against accidental runs — an accidental uninstall stops a live service, which is exactly why it exists. Non-interactive calls are refused before any action unless the environment variable `AGORA_UNINSTALL_CONFIRM` equals the realpath of the resolved home; the refusal prints the exact command to run (`AGORA_UNINSTALL_CONFIRM=<realpath> agora-uninstall`). Interactive runs prompt once: type the printed realpath verbatim to proceed. There are no path-based exemptions. The gate only prevents accidental triggers — it is not a security boundary against deliberate same-user actions. It stops the service and removes the systemd units, the MCP registration, the bin links, the plugin, the payload and the service metadata — after that, no path can bring the service back. `AGORA_HOME` is kept by default (your `root.token` credentials and `.agora/worker-home/` token copies stay); add `--purge-home` to remove it too — the home is re-discovered from the env/pointer/default chain, never a path you type. Uninstall does not reclaim task envs nor stop worker containers — that is the daemon reclaimer's job: let in-flight tasks reach a terminal state before uninstalling, and stop any leftover containers by hand. (Skills copied under `~/.config/opencode/skills/agora-*` are inert markdown playbooks — no execution surface, no revival path; delete them manually if you want them gone.)
