# outcomes

Operational Strategy & Tactics (S&T) outcome layer for **Tern**, **`omp`**, and **`wm3`/Tether**.

Grounded in Goldratt's / Muness's S&T Trees (`https://muness.com/posts/on-s-and-t-trees/`):
- **Every Step at every depth (`0..N`)** pairs **Strategy** (What/Why), **Tactic** (How), **Necessity**, **Tactic Justification** (Parallel Assumption), and **Sufficiency** (how child steps collectively cover the parent strategy).
- **Zoomable tree traversal** in Tern and `omp`: root overview → zoom into any step, with an **ancestor spine** (direct path only, parent siblings hidden), the step's S&T card, its sub-steps, and **Add sub-step** at any leaf.
- **Sessions at every level (`0..N`)**: tracks live Tern panes (`tern inspect`) and resumable `omp` sessions in `~/.outcomes/sessions.json` so every step supports **Open existing session** and **Start new session**.
- **Direct Tether Swarm integration**: `tether_client.py` talks directly to `wm3/tether` (`WMMM_TETHER` or `http://<tailscale-ip>:8733`) for `/chats` Swarm peers and `move`, degrading cleanly to local sessions when Tether is offline.

## Layout

- **`outcomes_core/`** — Python 3.9+ stdlib-only Git-backed Outcome Store (N-level S&T Steps, progressive S&T rigor gating on `selected`, CAS `.revision`, inline `edit_step`, stance-explicit steer/note/pause, append-only boundary checkpoints, dirty-worktree archive guard, recursive Context Packs), worktree hydration (`git worktree` with unborn-repo fallback + `mise`/venv/skills, opt-in `ovnfs`), `SessionRegistry` + absolute `omp`/`tern` resolution, capability-tagged hardware dispatch, and `TetherClient`.
- **`tern-plugin/`** — Tern plugin (`plugin.toml`, `host.luau` service, `ui.luau` + `pane.css` client UI, `window.luau` commands): the Outcomes block with a **Tree** view (N-level rails; done steps hidden until **Show done** or `h`) and a **Map** view (`m`), the focused step's card with its Aim → Ship stage, open or start an agent session at any step, and add sub-steps.
- **`omp-extension/`** — Native `omp` plugin (`@oh-my-pi/pi-tui` JSX + TSP nodes): `/outcomes` + `Alt+O` N-level zoomable S&T overlay, above-editor status widget, `context` pack injection, live session recording, and `agent_end` deterministic checkpoints.
- **`cli/outcomes.py`** — Headless JSON/text CLI (`list`, `detail`, `add`, `edit`, `steer`, `promote`, `sufficiency`, `checkpoint`, `session-record`, `launch`, `hydrate`, `archive`, `swarm peers|move`).

## Install locally

```sh
# 1. Link the native omp plugin (renders natively inside Tern via pi-tui/TSP)
omp plugin link /home/muness/src/open-horizon-labs/outcomes/omp-extension

# 2. Link the native Tern sidebar/pane block plugin
tern plugin link /home/muness/src/open-horizon-labs/outcomes/tern-plugin

# 3. Optional Tether Swarm endpoint (auto-discovers Tailscale IP:8733 by default)
export WMMM_TETHER="http://<tailscale-ip>:8733"
```

## Verify

```sh
python3 -m unittest discover -s tests -v
```
