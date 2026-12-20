# outcomes

An outcome layer for agent work in **Tern**, **`omp`** and **Tether**. Work is entered by *outcome* rather than by session: a Strategy & Tactics (S&T) tree records why each piece of work exists, and every step on it can open its own agent session, in its own worktree, with that reasoning already loaded.

![The Outcomes pane in Tern: the path back to the root, the focused step with its Aim → Ship stage, and its sub-steps](docs/tern-outcomes.png)

*The Outcomes pane in Tern, zoomed into one step. Above it: the path back to the root. On the card: the step's goal, its stage in the Open Horizons workflow, and its agent. Below: its sub-steps, done ones shown.*

## What it does

Grounded in [S&T trees](https://muness.com/posts/on-s-and-t-trees/):

- **Every step, at any depth,** pairs a **Strategy** (what and why) with a **Tactic** (how), plus why it is necessary, why this way and not another, what would prove it wrong, and how its sub-steps together cover it.
- **Zoom to stay oriented.** Zooming into a step keeps the direct path back to the root and drops everything else, so local work stays tied to the reason for it. Tern has a Tree view and a Map view; `omp` has an overlay.
- **An agent at every step.** Open the step's existing session, start a new one, or in Tern hand the step an agent that is already open in the window. New sessions run in a per-step git worktree; every session on a step receives its context pack.
- **Decisions surface upward.** A step waiting on you is marked at every level above it.
- **Tether Swarm aware.** Lists Swarm peers and moves a step's chat between them; falls back to local sessions when Tether is offline.

## The Open Horizons workflow

Each step carries a stage, and the stages are the [Open Horizons skills](https://github.com/open-horizon-labs/skills):

```
aim → problem-space → problem-statement → problem-weave → solution-space → execute → ship
```

Tern shows them as five: **Aim**, **Problem** (the three problem stages), **Solution**, **Build**, **Ship**.

**The stage follows the skills.** The skills keep their working notes in `.oh/<session>.md`. In an `omp` session bound to a step, the extension reads the newest of those files at the end of each turn and sets the step's stage from the phase it has reached. You can also set it yourself: click a stage or **Next** in Tern, `outcomes stage STEP next`, or the `outcome_tree` tool's `stage` action.

**What each skill settles lands on the step.** The skills answer the same questions an S&T step asks:

| Skill | Stage | Recorded on the step |
|---|---|---|
| `/aim` | Aim | Strategy: the change wanted and why; what would show it was wrong |
| `/problem-space`, `/problem-statement` | Problem | Constraints as notes; the chosen framing sharpens the Strategy |
| `/problem-weave` | Problem | One sub-step per candidate tactic, and the group that together covers the parent |
| `/solution-space` | Solution | Tactic and why this way; each candidate marked selected, rejected or deferred |
| `/execute` | Build | Decisions as they are made; new sub-steps when the work forks |
| `/ship` | Ship | The step is marked done |

A sub-step cannot be marked *selected* until it says why it is necessary, why this way, what would invalidate it, and which group of siblings it belongs to. The store refuses the change and names what is missing.

**Challenge at any stage.** From a step in Tern, **Challenge**, **Align** and **Salvage** open a new agent session seeded with `/dissent`, `/review` or `/salvage` and the step's context pack. The verdict is recorded on the step, shown in its details, and included in every later context pack.

**Every session starts with the reasoning.** A step's context pack is generated Markdown: the path from the root down to the step, its sub-steps and their coverage, its stage, earlier challenges, recent notes, and the latest checkpoints. The `omp` extension gives it to the agent as a hidden message when the session takes a step, and again when the session is handed a different one.

**Skills travel with the work.** A repo on a step can list skills; hydrating the step's worktree links them into `<worktree>/.agents/skills/`.

### The `outcomes` skill

`omp-extension/skills/outcomes/` teaches an agent to do this itself: find out whether the repository it is in is on the tree, add it if not, bind the session, and write each skill's result to the right place as it works through aim → ship. `omp` loads it with the extension. For other agents, link it into your skills directory:

```sh
ln -s "$PWD/omp-extension/skills/outcomes" ~/.agents/skills/outcomes
```

## Layout

- **`outcomes_core/`** — Python 3.9+, standard library only. The Git-backed outcome store (N-level steps, the *selected* gate, a revision file other tools watch, notes and steers, append-only checkpoints, an archive guard for dirty worktrees, context packs); worktree hydration (`git worktree` plus `mise`, venv and skills; `ovnfs` optional); the session registry; capability-tagged dispatch; the Tether client.
- **`tern-plugin/`** — Tern plugin (`plugin.toml`, `host.luau` service, `ui.luau` + `pane.css` client UI, `window.luau` commands): the Outcomes block with a **Tree** view (done steps hidden until **Show done** or `h`) and a **Map** view (`m`), the focused step's card with its stage, an agent at every step, and adding sub-steps.
- **`omp-extension/`** — `omp` plugin: `/outcomes` and `Alt+O` open the tree overlay; a widget above the editor shows the bound step; `/outcome-bind` and `/outcome-split`; the `outcome_tree` tool; context pack injection; session recording and a checkpoint at the end of each turn; the `outcomes` skill.
- **`cli/outcomes.py`** — the headless CLI, text or `--json`: `list`, `detail`, `add`, `edit`, `steer`, `promote`, `sufficiency`, `stage`, `adversarial`, `checkpoint`, `session-record`, `pack`, `hydrate`, `launch`, `agent-tabs`, `attach`, `archive`, `match-cwd`, `match-pane`, `dispatch-plan`, `swarm`.

## Install

From a checkout of this repository:

```sh
omp plugin link "$PWD/omp-extension"     # overlay, widget, tool, skill
tern plugin link "$PWD/tern-plugin"      # the Outcomes pane

# Optional: Tether endpoint (defaults to this machine's Tailscale IP, port 8733)
export WMMM_TETHER="http://<tailscale-ip>:8733"
```

In Tern, open the pane from the command palette: **Open Outcomes S&T Tree**. The store lives at `~/.outcomes/store` unless `OUTCOMES_STORE` says otherwise.

## Verify

```sh
python3 -m unittest discover -s tests -v
```
