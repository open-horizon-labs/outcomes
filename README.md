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
- **A step's whole story in one place.** The pane's **Open notes** button (in a step's details) shows one document beside the pane: where the step sits, its reasoning, every note and decision, challenges, checkpoints, sub-steps, and the `.oh/*.md` notes of the agents that worked on it. It is a read-only copy kept outside the tree (`~/.cache/outcomes/records/`), rebuilt each time you open it. `outcomes record STEP` prints the same document.
- **Tether Swarm aware.** Lists Swarm peers and moves a step's chat between them; falls back to local sessions when Tether is offline.

## The Open Horizons workflow

Each step carries a stage, and the stages are the [Open Horizons skills](https://github.com/open-horizon-labs/skills):

```
aim → problem-space → problem-statement → problem-weave → solution-space → execute → ship
```

Tern shows them as five: **Aim**, **Problem** (the three problem stages), **Solution**, **Build**, **Ship**.

**Assign an agent.** Choose **Use …** in the step's agent menu, or launch an agent. The selected `omp` session replies with the goal and its first intended action, then waits. A busy agent finishes its turn first. The pane distinguishes queued, picked up and acknowledged. If it can’t verify a reply, check the agent tab before selecting the agent again. Focusing a tab or recording progress does not ask again.

**Click a stage to run its skill.** **Solution** asks the assigned agent to run `solution-space`, even if Solution is already highlighted. The CLI equivalent is `outcomes next STEP --stage solution-space`. The click requests work; it doesn't mark progress. To record a stage without running it, use `outcomes stage STEP STAGE` or `outcome_tree`'s `stage` action. The extension also reads the newest `.oh/<session>.md` at the end of a work turn.

**Next runs the next stage.** Press **Next** in Tern, run `outcomes next STEP`, or type `/next` in the agent's chat. The request waits until the agent picks it up, including while it acknowledges an assignment. If there is no agent, the pane asks you to open one instead of changing the stage.

**Play starts Autopilot.** The workflow appears beneath each step with its own open agent. Press the triangle to start at the current stage, or continue from a stage that agent already picked up and recorded. Autopilot shows a five-second countdown before each automatic advance. Press Pause to cancel the next stage without interrupting the current turn, or choose a stage to turn off Autopilot and run just that skill. Autopilot waits for recorded progress, stops for decisions and open questions, and never runs **Ship**. On the command line, use `outcomes autopilot STEP play` to start, `on` to arm it without starting, and `off` to stop it.

**Find the agent from the step.** Click a named agent pill to jump to that open Tern conversation without launching or moving it. The pill is green while the agent is working; a collapsed branch shows the individual workers below it too. A step in Build is highlighted even before its agent starts.

**See delegated work.** When a named omp helper takes on a step, start its task text with `[outcome-build:STEP_ID]` on a line of its own, using the exact step ID. That step shows **Building: name** during the helper’s turn. A normal finish clears it; loss of contact shows **Unconfirmed** briefly instead. To talk to the helper, open the parent’s omp Agent Hub (`Ctrl+S` by default), select the helper and press `Enter`. It shares the tab, not the assignment.

**A step starts knowing what was decided.** Link a step to its subject in wm3 (`outcomes edit STEP --concept KEY`; agents do this themselves) and its context pack, and **Open notes**, carry what wm3 knows about it and about the steps above: the description, what it connects to, and dated notes on earlier work. Needs `wm-here` from wm3; without it nothing changes.

**Suggestions wait for your yes.** A step an agent suggests shows as **Proposed**, with **Accept**, **For later** and **No** on its row and card. It is left out of progress counts until you accept it; accepting a sub-step accepts the proposals above it. `outcomes promote STEP --disposition selected|deferred|rejected` does the same.

**Options stay in the tree.** **Not chosen** means an alternative was considered but not picked. It stays under **Show closed**, without counting as done. **For later** means the option was set aside to revisit.

**Wrap up finishes, pushes and closes.** **Wrap up** in a step's menu (or `outcomes wrap-up STEP`) asks the step's agent to add a note on what was learned, commit and push the work, run `outcomes project push`, and then mark the step done. Once the step is done and none of its worktrees has changes that are not committed, and the agent has stopped, Tern closes that step's agent tab and shows **Undo** for 15 minutes. If something is not committed the tab stays open and Tern says so. **Undo** reopens the step; the conversation is still there: **Resume this step's agent** opens it again.

**What each skill settles lands on the step.** The skills answer the same questions an S&T step asks:

| Skill | Stage | Recorded on the step |
|---|---|---|
| `/aim` | Aim | Strategy: the change wanted and why; what would show it was wrong |
| `/problem-space`, `/problem-statement` | Problem | Constraints as notes; the chosen framing sharpens the Strategy |
| `/problem-weave` | Problem | One sub-step per candidate tactic, and the group that together covers the parent |
| `/solution-space` | Solution | Tactic and why this way; each candidate marked selected, rejected or deferred |
| `/execute` | Build | Decisions as they are made; new sub-steps when the work forks |
| `/ship` | Ship | The step is marked done |

A sub-step can be marked *selected* the moment it is chosen. What it does not yet say (why it is necessary, why this way, what would invalidate it, which group of siblings it belongs to) is counted on the step as gaps, to fill in when known.

**Check the work at any stage.** Choose **Dissent**, **Review** or **Salvage** on the right of the workflow row or in **Open agent tabs**. If the row shows several agents, choose the session to check. The check runs in that conversation and pauses Autopilot without changing the stage. For an independent check, use the step menu’s **in new session** actions. Recorded verdicts appear in the step’s details and later context packs.

**Every session starts with the reasoning.** A step's context pack is generated Markdown: the path from the root down to the step, its sub-steps and their coverage, its stage, earlier challenges, recent notes, and the latest checkpoints. The `omp` extension gives it to the agent as a hidden message when the session takes a step, and again when the session is handed a different one.

**Skills travel with the work.** A repo on a step can list skills; hydrating the step's worktree links them into `<worktree>/.agents/skills/`.

### The `outcomes` skill

`omp-extension/skills/outcomes/` teaches an agent to do this itself: find out whether the repository it is in is on the tree, add it if not, bind the session, and write each skill's result to the right place as it works through aim → ship. Asked to, it also brings the tree up to date from the session it is in: in `omp`, type `/outcomes` followed by what you want, for example `/outcomes put this project on the tree` or `/outcomes record what this session did`. It is installed with the plugins: `omp` loads it with the extension, and the install below links it into `~/.agents/skills` for other agents (and into `~/.claude/skills` when Claude Code is set up). Machines you add with `outcomes swarm add` get it the same way.

## Where the tree lives

A project's outcomes live in its own repository at `refs/outcomes/tree`. Git keeps their commit history without adding a branch or tag to GitHub. The tree and its notes have the repository's visibility. A normal clone or code push doesn't transfer this ref; run `outcomes project init` after cloning and `outcomes project push` to share your changes.

```sh
outcomes project            # where this repository's outcomes are kept
outcomes project init       # start keeping them in this repository (fetches them if the remote already has them)
outcomes project push       # merge in what the remote has, then push
outcomes project pull       # merge in what the remote has
```

Every checkout sees the same tree in a linked worktree under `~/.outcomes/projects/NAME`. Switching code branches doesn't change it. `push` and `pull` merge concurrent changes step by step.

**Upgrading from the `outcomes` branch:** `init`, `push` and `pull` move an existing data worktree in place. Sync reads both histories during the transition and pushes only the new ref. Update each machine before retiring the old remote branch; an older client can recreate it. Verify the old tip is an ancestor of the published tree before deleting that branch. Never merge it into `main`.

Run in a repository that keeps its own outcomes, the CLI uses that tree. Anywhere else it uses the computer's own tree at `~/.outcomes/store`. `outcomes project init --adopt` moves that tree into the repository you are in, history included, and leaves `~/.outcomes/store` as a link to it, so the pane, the `omp` plugin and `swarm continue` carry on unchanged.

## Continuing on another machine

Say "keep going on studio" and the step moves there. Any machine your own `ssh` gets into will do; nothing needs setting up on it first.

In the Outcomes pane, a step's menu (right-click, or the card's "…") lists your machines as "Continue on studio": the ones Tern knows and your other computers on your tailnet. One click does the whole move in a tab that shows each step, and a machine that is new is set up on first use.

```sh
outcomes swarm continue STEP --on studio    # or the short form: outcomes continue STEP --on studio
```

It prints one line per step and stops at the first one that fails, saying what to do:

1. Checks that your `ssh` gets into the machine. If it does not, that is the only thing missing.
2. Adds the machine to Tern (`tern remote setup`), makes Tern there come back after a reboot, installs `omp` (the same version as here, checksum-verified) if it is missing, and copies this version of Outcomes over with its `omp` and Tern plugins. The machine needs `git` and `python3`; nothing is installed with `sudo`, and the machine needs no GitHub access.
   If the machine lacks a sign-in this computer has (a provider `omp` uses, or GitHub with `gh`), the machine starts that sign-in itself (`gh` is installed without `sudo` if missing) and the command prints an `ask:` line for each: a link to open and approve, and for GitHub a code to enter there. Any browser on any device works. Each machine gets logins of its own; nothing is copied between machines. The command opens no browser and does not wait for you, unless you are watching it in a terminal: the rest carries on, and `outcomes swarm sign-in studio` says how the sign-ins went. An agent that ran it gives you the links in its reply.
   When your browser is not on this computer, a provider's last page does not load. Give its address back with `outcomes swarm sign-in studio --answer PROVIDER=ADDRESS` (or tell the agent).
3. Shares the tree both ways: what was recorded on either machine is kept on both.
4. Brings the step's worktrees over as they are, uncommitted and untracked files included (ignored files stay behind), without touching your working tree here. Work changed on the other machine since is never overwritten: it stops and says so.
   A step with no worktree here brings the folder its conversation works in instead: the same place under your home directory there, with the repositories in it that the conversation worked in. A repository that already has work of its own on the other machine is left as it is, and the line says so.
5. Brings this step's conversation, so the agent there resumes it.
6. Starts the step's agent in Tern on that machine, where it keeps running when you disconnect, opens it in your Tern window, and notes "Continued on studio" on the step.

Run it again any time; what is already there is left alone. `--dry-run` lists what it would do and changes nothing.

`outcomes swarm add studio` does only step 2's setup, to get a machine ready. `outcomes swarm sign-in studio` does only the sign-ins (providers and GitHub), or says how the ones under way went. `outcomes swarm pair studio` shows a code that pairs a phone with that machine (it works once, for 10 minutes). `outcomes swarm machines` lists the machines a step can continue on. `outcomes swarm peers` lists the machines Tern knows and your Tether Swarm peers.

## Layout

- **`outcomes_core/`** — Python 3.9+, standard library only. The Git-backed outcome store (N-level steps, the *selected* gate, a revision file other tools watch, notes and steers, append-only checkpoints, an archive guard for dirty worktrees, context packs); worktree hydration (`git worktree` plus `mise`, venv and skills; `ovnfs` optional); the session registry; capability-tagged dispatch; the Tether client.
- **`tern-plugin/`** — Tern plugin (`plugin.toml`, `host.luau` service, `ui.luau` + `pane.css` client UI, `window.luau` commands): the Outcomes block with a **Tree** view (closed steps hidden until **Show closed** or `h`) and a **Map** view (`m`), the focused step's card with its stage, an agent at every step, and adding sub-steps.
- **`omp-extension/`** — `omp` plugin: `/outcomes` alone and `Alt+O` open the tree overlay, and `/outcomes` followed by a request hands that request to the agent with the skill; a widget above the editor shows the bound step; `/outcome-bind` and `/outcome-split`; the `outcome_tree` tool (it can also bind the session to a step); a note on the turn whenever a stage skill runs (`aim`, `problem-statement`, `solution-space`, `ship`…) saying what that stage writes to the tree, so the stock skills stay unchanged; context pack injection; session recording and a checkpoint at the end of each turn; the `outcomes` skill.
- **`cli/outcomes.py`** — the headless CLI, text or `--json`: `list`, `detail`, `add`, `edit`, `steer`, `promote`, `sufficiency`, `stage`, `next`, `autopilot`, `wrap-up`, `adversarial`, `checkpoint`, `session-record`, `pack`, `record`, `hydrate`, `launch`, `agent-tabs`, `step-tabs`, `attach`, `archive`, `match-cwd`, `match-pane`, `dispatch-plan`, `swarm` (`peers`, `add`, `continue`, `pair`, `move`), `continue`.

## Install

The tree shows workers from connected Tern machines that share this project. Remote labels include the machine and session, plus the step on collapsed branches. They’re read-only; only local agents can be focused or given work here. A coverage notice flags missing or stale observations. Sessions registered before this update may need to be bound again.

Run **Check worker visibility** in Tern’s command palette to see active and observed counts by machine. **Partial** means some bindings or activity could not be verified. **Unknown** or **unavailable** does not mean idle.

From a checkout of this repository:

```sh
python3 cli/outcomes.py install          # the omp plugin, the Tern pane and the skill; safe to run again

# Optional: Tether endpoint (defaults to this machine's Tailscale IP, port 8733)
export WMMM_TETHER="http://<tailscale-ip>:8733"
```

In Tern, open the pane from the command palette: **Open Outcomes S&T Tree**. The store lives at `~/.outcomes/store` unless `OUTCOMES_STORE` says otherwise.

## Verify

```sh
python3 -m unittest discover -s tests -v
```
