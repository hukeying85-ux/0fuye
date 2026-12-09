# Arena Console 2.1

Arena Console is the three-layer workbench on port **17900**:

- `data.py` — repository snapshots and derived ledgers
- `bridge.py` — live Git mailbox/desktop bridge, queue inspection, chat archive storage
- `server.py` — relative-path JSON API and static UI
- `assets/index.html` — responsive Chinese-language workbench

Start it for the Arena preview or a LAN-bound sandbox:

```bash
python3 console/run.py --host 0.0.0.0 --port 17900
python3 console/tests.py
python3 arena-desk/tests/test_workbench.py
```

The browser only calls relative `/api/...` routes. No CDN, external fonts, localhost API URLs, or host/origin allowlist is required.

## Workbench areas

- **打通台式机** — `desk.py doctor`, heartbeat/self-heal, latest ping hardware details, Tailscale address, cross-branch queue order, receipt viewer, CPU-safe dispatch.
- **对话存档** — read/create/append `arena-desk/data/chats/*.json`. Chat saves are local workspace edits; this UI does not commit or push them.
- **Drive 月计划** — display the saved monthly organization plan and root snapshot. It never moves or creates Drive files.
- **桌面磁盘** — display the last disk survey and risk-ranked reclaim notes. It never deletes workstation files.
- Existing skills, conversation/job ledger, repair queue, network diagnostics, size rules, and bundle export remain available.

## Live desktop APIs

| Route | Method | Behavior |
|---|---|---|
| `/api/desk` | GET | Refreshes Arena/mailbox refs, runs `tools/desk.py doctor --no-fetch`, and adds current worker/self-heal/heartbeat plus the latest ping receipt. `?refresh=1` forces a ref refresh. |
| `/api/queue` | GET | Shows every remote `arena/*` branch, pending inbox jobs, effective execution order, duplicate job IDs, and which refs were in the worker's latest report. `?refresh=1` forces a refresh. |
| `/api/receipt?id=<job-id>` | GET | Reads a validated receipt from `hub/mailbox:outbox/<id>.json`. |
| `/api/dispatch` | POST JSON | Queues one allowlisted job through `tools/desk.py run --no-wait`; never executes shell commands in the web server. |
| `/api/refresh` | POST JSON | Force-fetches the remote queue refs. |
| `/api/chats` | GET/POST JSON | List/read archives; create with `action=create`; append with `action=append` and an existing `id`. |
| `/api/drive` | GET | Saved Drive monthly plan + root snapshot. |
| `/api/disk` | GET | Saved disk facts + reclaim plan. |

While the bridge tab is open, a newly dispatched job is checked against `/api/receipt` immediately and every 30 seconds until its receipt arrives; opening the bridge again resumes the check. The last 12 indexed receipts remain clickable for detail inspection.

## Desktop-local deployment

After the desktop worker has checked out this branch, `python3 tools/desk.py run sync --json '{"console":true}' --note "start Arena Console" --timeout 120 --no-wait` starts `skills/cgmd-hub/runner/Deploy-Console.ps1`. It launches `console/run.py` on `http://127.0.0.1:17900`, verifies the listener is loopback-only, and refuses to kill an unrelated process already using that port. It creates no scheduled task, registry Run key, firewall rule, or LAN listener. This `console:true` path does not deploy or start the legacy `code/panel` Arena Desk app.

Allowed normal dispatches are `ping`, `selfcheck`, `deskdiag`, and **`files` with `action=survey` only**. The UI/server reject arbitrary kinds and command arguments. GPU-held kinds from `DESKTOP-DOWN-HOLD-GPU.md` are blocked by default; an override requires `override_gpu_hold: true`, the exact confirmation `OVERRIDE GPU HOLD`, a non-empty reason, and the loaded worker advertising that kind. No GPU job is queued unless all of those checks pass.

Example safe request:

```json
{"kind":"files","note":"refresh disk survey"}
```

## Queue fairness fix

`skills/cgmd-hub/runner/Invoke-CgmdMailbox.ps1` now persists per-peer-ref last-scan times and uses least-recently-scanned order, so one low-hex `arena/*` branch cannot consume the single peer-job budget on every poll. The worker status publishes the scheduler and rotation map so the queue page can reflect the loaded worker's order. The live desktop remains on the older worker until that branch loads this update; the UI identifies the currently active scheduler rather than claiming the patch is deployed.

## Data safety

- Mailbox refresh updates `refs/remotes/origin/*` only; it never changes the checked-out branch or worktree.
- The dispatch API has no shell mode. GPU kinds are blocked by the policy gate unless the caller supplies the explicit override fields.
- Chat archive writes are atomic, ID/path validated, and capped at 400 messages per archive.
- Drive and disk pages are evidence snapshots, not remote mutation tools.
- No automatic startup task is created.
