# Outcomes

Track coding-agent work by goal in a Git-backed Strategy & Tactics tree. Inside [Tern](https://build.stencil.so/tern) (free) with [`omp`](https://github.com/can1357/oh-my-pi), one pane shows which agents are running, what they need from you, and why you chose each approach. You can also wire the same tree into your own environment or pair it with our custom wm³ and Tether stack.

![Tern’s Outcomes pane showing the tree for sharing search filters: one proposed step, one step in Build, and two sub-steps underneath.](docs/tern-outcomes.png)

[Get started](#get-started) · [Create a step](#create-your-first-step) · [Work with agents](#work-with-agents) · [Share with your team](#share-with-your-team) · [Custom integrations](#custom-integrations) · [Contribute](#contribute)

## Get started

Requires [Tern](https://build.stencil.so/tern) (free), [`omp`](https://github.com/can1357/oh-my-pi), Python 3.9+, and Git.

Clone Outcomes and link the Tern pane, `omp` plugin, and skill:

```sh
git clone https://github.com/open-horizon-labs/outcomes.git "$HOME/src/outcomes"
outcomes() { python3 "$HOME/src/outcomes/cli/outcomes.py" "$@"; }
outcomes install
```

Add the `outcomes()` line to `~/.bashrc` or `~/.zshrc` to keep it in future shells. Then open Tern’s command palette and run **Open Outcomes S&T Tree** (or press **Alt+O** / run `/outcomes` inside `omp`).

<details>
<summary>Optional: install the Open Horizons workflow skills (Aim → Ship)</summary>

The `outcomes` skill manages the tree. Add the [Open Horizons skills](https://github.com/open-horizon-labs/skills) to run **Aim**, **Problem**, **Solution**, **Build**, **Ship**, **Dissent**, **Review**, and **Salvage** from the pane:

```sh
git clone https://github.com/open-horizon-labs/skills.git "$HOME/src/oh-skills"
mkdir -p "$HOME/.agents/skills"
for skill in aim problem-space problem-statement problem-weave solution-space execute ship dissent review salvage; do
  dest="$HOME/.agents/skills/$skill"
  [ -e "$dest" ] || [ -L "$dest" ] || ln -s "$HOME/src/oh-skills/$skill" "$dest"
done
```

</details>

## Create your first step

Open a Git repo in Tern and start `omp`. Ask it to add a goal to the tree:

```text
/outcomes Add a goal to keep search filters when sharing a link, storing the filters in the URL.
```

Every step pairs a **strategy** (what changes for the user) with a **tactic** (your current approach). From the Tern pane, click **+ New** for a top-level goal or **Add sub-step** to break work down, then switch to **Map** to zoom through branches.

![Map view connecting the shared-link goal to three child steps, then splitting URL restoration into reading filters and ignoring invalid prices.](docs/tern-map.png)

To sketch ideas without starting them, ask the agent to propose a step:

```text
/outcomes Propose a Copy link button under the shared-link goal. Don’t build it yet.
```

**Proposed** steps stay out of your progress count until you pick **Accept**, **For later**, or **No**.

## Work with agents

- **Launch or attach:** Click **Open agent** to start an `omp` tab in its own worktree with the step’s context pack, or pick an existing tab from **Use …** in the agent menu. Click any agent’s name in the tree to jump to its tab.
- **Run the workflow:** Click **Solution**, **Build**, or **Next** to advance stages, or **Play** for autopilot (pauses whenever the agent needs you, and always stops before **Ship**). Run **Dissent**, **Review**, or **Salvage** at any stage.
- **Close it out:** Click **Wrap up** to have the agent record what it learned, commit and push its changes, sync the project tree, and mark the step done.

Questions from nested steps surface at the top of the tree:

![The Restore filters step asks whether to swap an inverted price range or ignore both prices, while the header flags one pending decision.](docs/tern-decision.png)

Click **Decide**, enter your answer, and save. The decision clears the blocker and goes straight into the context pack for future agents.

## Share with your team

By default, your tree lives locally in `~/.outcomes/store`. To share a tree inside a repository instead:

```sh
outcomes project init
outcomes project pull
outcomes project push
```

Project trees live at `refs/outcomes/tree`, separate from code branches and tags. Anyone who can read the repository can read the notes you push. Set `OUTCOMES_STORE` to the path `init` prints if you want Tern and `omp` to open that project tree by default.

To hand an active step to another machine over SSH, pick **Continue on …** in the step menu or run `outcomes continue STEP_ID --on studio`. Outcomes syncs the tree, uncommitted work, and conversation, then opens the agent on the remote host.

## Custom integrations

Use Outcomes directly in Tern and `omp`, wire it into your own environment, or run it on our custom wm³ and Tether stack.

### Your own environment

The store is plain Git and every action is available through a headless JSON CLI (`outcomes --json list --fast`, `detail`, `pack`, `steer`, `next`; run `outcomes --help` for the full set) plus `/outcome-bind` and the `outcome_tree` tool inside `omp`. You can drive the tree from your own editor, scripts, or agent harness without being tied to our UI.

### Example custom stack: wm³ and Tether

Pairing Outcomes with our custom wm³ and Tether stack adds cross-machine memory, swarm orchestration, and a dedicated memory pane inside Tern:

- **Prior decisions in context packs:** Tether and wm³ extract concepts, thoughts, and relationships across past sessions and machines. Linking a concept (`outcomes edit STEP_ID --concept KEY` via `wm-here`) pulls earlier decisions into the next agent’s context pack.
- **Swarm HTTP API:** Build custom clients, follow chats, and dispatch `omp`, Codex, or Pi turns across machines, or move idle neutral-workspace `omp` sessions between hosts.
- **wm³ pane in Tern (requires Tether):** An example of the custom Tern integrations built on this stack, sitting beside Outcomes with **Map**, **Thoughts**, and **Named things** views.

![wm³ Map view in Tern showing concept cards, solid relationship links, dashed Dreams associations, and the Price range validation detail card with related concepts, dream associations, earlier work, and Start a session.](docs/tern-wm3-map.png)

**Map** plots extracted concepts and links, overlays associative **Dreams** curves, and lets you open a fresh `omp` tab preloaded with wm³’s brief via **Start a session**.

![wm³ Thoughts view in Tern searching for “price”, listing summarized thoughts alongside full-text matches from past sessions.](docs/tern-wm3-thoughts.png)

**Thoughts** searches summarized notes and full-text matches across all sessions; open any hit to read the original exchange and start a session directly from that passage.

Tether and wm³ are closed source. Contact **Drazen or Muness** for licensing or custom integrations.

## Contribute

| Area | Path |
| --- | --- |
| CLI and JSON interface | [cli/outcomes.py](cli/outcomes.py) |
| Store, Git sync, and worktrees | [outcomes_core/](outcomes_core/) |
| Tern pane | [tern-plugin/](tern-plugin/) |
| `omp` extension and skill | [omp-extension/](omp-extension/) · [SKILL.md](omp-extension/skills/outcomes/SKILL.md) |

Run `python3 -m unittest discover -s tests -v` from the checkout. For the thinking behind the tree, see [Strategy & Tactics trees](https://muness.com/posts/on-s-and-t-trees/).
