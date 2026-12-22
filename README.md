# Outcomes

Find work by goal instead of hunting through terminal tabs. Outcomes shows which agents are working, what they need from you and why you chose an approach. Open a step to resume its session in Tern or `omp`.

![Tern’s Outcomes tree for sharing search filters. One change is proposed, one is in Build and two smaller steps sit underneath it.](docs/tern-outcomes.png)

[Set up](#set-up) · [Create a step](#create-your-first-step) · [Work with an agent](#work-with-an-agent) · [Share a tree](#share-a-tree-with-your-team) · [Contribute](#contribute)

## Set up

The CLI needs **Python 3.9+** and **Git** with your name and email configured. No extra Python packages or background service. For project trees, Git must support `git worktree add --orphan`.

| If you want to… | Also install |
| --- | --- |
| Browse the tree beside your terminal | Tern |
| Give a step to a coding agent | `omp`, signed in to a model provider |
| Run the workflow from the pane | Both, plus the [Open Horizons skills](https://github.com/open-horizon-labs/skills) |

Clone Outcomes once. Keep the checkout: the plugins link to it.

```sh
git clone https://github.com/open-horizon-labs/outcomes.git "$HOME/src/outcomes"
outcomes() { python3 "$HOME/src/outcomes/cli/outcomes.py" "$@"; }
outcomes --help
```

The function makes `outcomes` available in this shell. Add that line to `~/.bashrc` or `~/.zshrc` to keep it.

**CLI only?** Skip to [your first step](#create-your-first-step). Otherwise, choose one:

| Your setup | Run |
| --- | --- |
| `omp`, with or without Tern | `outcomes install` links the `omp` plugin, the `outcomes` skill and the Tern pane if available. |
| Tern without `omp` | `tern plugin link "$HOME/src/outcomes/tern-plugin"` |

Start a fresh `omp` session. If Tern is already open, run `tern plugin reload outcomes`.

<details>
<summary>Install the workflow skills for omp</summary>

The `outcomes` skill manages the tree. The separate Open Horizons skills do the work behind **Aim**, **Problem**, **Solution**, **Build** and **Ship**. If you don’t already have them:

```sh
git clone https://github.com/open-horizon-labs/skills.git "$HOME/src/oh-skills"
mkdir -p "$HOME/.agents/skills"
for skill in aim problem-space problem-statement problem-weave solution-space execute ship dissent review salvage; do
  dest="$HOME/.agents/skills/$skill"
  if [ ! -e "$dest" ] && [ ! -L "$dest" ]; then
    ln -s "$HOME/src/oh-skills/$skill" "$dest"
  fi
done
```

Start a new `omp` session after linking the skills.

</details>

## Create your first step

In a checkout of **your own project** with at least one commit, run `outcomes project`. For this walkthrough, pick a repo that uses “this computer’s tree” so the CLI, Tern and `omp` all show the same steps.

```sh
cd "$(git rev-parse --show-toplevel)"
outcomes add "Keep search filters when sharing a link" \
  --strategy "Anyone opening a shared catalog link sees the same products as the sender." \
  --tactic "Store the filters in the URL." \
  --repo "$(basename "$PWD")::primary:$PWD"
outcomes list --fast
```

`add` prints a step ID. The **strategy** says what changes for the user. The **tactic** is your current approach. `--repo` points the agent at your local checkout; the empty field after the name means no remote URL is needed.

In Tern’s command palette, choose **Open Outcomes S&T Tree**. Select your step, then **Add sub-step**. Try *Restore filters from the URL* and *Keep the Back button working*. Switch to **Map** and click a step to zoom in.

![Map view connects the shared-link goal to three approaches, then splits URL restoration into reading filters and handling invalid prices.](docs/tern-map.png)

In `omp`, **Alt+O** or `/outcomes` opens the tree. You can also ask the agent to update it directly:

```text
/outcomes Propose a Copy link button under the shared-link goal. Don’t build it yet.
```

**Proposed** steps don’t count toward progress. Choose **Accept**, **For later** or **No**. You can still find rejected options under **Show closed**.

## Work with an agent

| In Tern | What happens |
| --- | --- |
| **Open agent** | Starts a session with the step’s context and a worktree for its linked repo. |
| **Use …** in the agent menu | Assigns an existing tab. The agent acknowledges the goal and waits. |
| **Solution** / **Build** / **Next** | Compare approaches, implement one, or run the next skill. |
| **Play** / **Pause** | Autopilot waits five seconds between stages. It stops for questions and before **Ship**. Pause cancels the next stage, not the current turn. |
| Click an agent’s name | Jump to its local tab. Green means working. Collapsed branches still show workers. Remote sessions are read-only. |
| **Dissent**, **Review** or **Salvage** | Check the work at any stage. |
| **Details → Open notes** | Read decisions, checkpoints and available `.oh` session notes. |

A question on a nested step shows up at the top of the tree. In this example, the agent needs a rule for a malformed link.

![The Restore filters step asks whether to swap an inverted price range or ignore both prices. The header shows one decision pending.](docs/tern-decision.png)

Click **Decide**, type your answer and press **Save** or Enter. The question clears and the answer stays in the step’s history. From a terminal, use the ID from `outcomes list --fast` and check the context pack the next agent will read:

```sh
outcomes steer STEP_ID steer "Ignore both prices and keep the other filters." --answer
outcomes pack STEP_ID
```

**Wrap up** asks the agent to record what it learned, **commit and push**, share the project tree and mark the step done. Tern closes the tab when the agent stops and the worktree is clean. For 15 minutes, **Undo** can reopen the step. It doesn’t undo a push.

<details>
<summary>Already working in omp, or scripting from a terminal?</summary>

- `/outcome-bind STEP_ID` attaches the current `omp` session. `/outcomes record what this session did` asks the agent to update the tree.
- `outcomes add "Restore filters from the URL" --parent STEP_ID` creates a child.
- `outcomes next STEP_ID --stage solution-space` asks the assigned agent to run a skill. `outcomes stage STEP_ID solution-space` only records progress.
- `outcomes --json list --fast` returns the tree without probing live agents. `outcomes --json detail STEP_ID` returns one step.
- `outcomes archive STEP_ID --status done` closes a delivered step. `outcomes edit STEP_ID --status active` reopens it.

</details>

## Share a tree with your team

By default, Tern and `omp` use `~/.outcomes/store`. The CLI also uses it unless the current repository has its own tree. To start a **separate** project tree or fetch one after cloning, run these commands in the project:

```sh
outcomes project init
outcomes project pull
# After making changes to the project tree:
outcomes project push
```

`init` prints the tree’s directory. Set `OUTCOMES_STORE` to that path in the environment that starts Tern and `omp` if you want them to show that tree too. This override also takes precedence over CLI auto-detection. If a step seems missing, check `outcomes project` and `echo "$OUTCOMES_STORE"`.

**Everyone who can read the repository can read the notes you push.** Outcomes stores them at `refs/outcomes/tree`, separate from branches and tags. Ordinary `git clone` and `git push` don’t transfer it. `outcomes project push` merges remote changes first.

<details>
<summary>Move an existing tree or upgrade from the old outcomes branch</summary>

- To move your **entire** machine tree and its history into a repository instead of starting a separate tree, use `outcomes project init --adopt`. It leaves `~/.outcomes/store` pointing to the moved tree.
- Upgrading? `project init`, `pull` and `push` migrate the old data checkout in place. Update every machine before retiring the old `outcomes` branch. Verify its tip is an ancestor of the published tree first. Never merge it into `main`.

</details>

## Continue on another machine

Choose **Continue on …** in the step menu, or use an SSH host you trust. The destination needs Git and Python 3. Preview the transfer first:

```sh
outcomes continue STEP_ID --on studio --dry-run
outcomes continue STEP_ID --on studio
```

This sets up Tern, `omp` and Outcomes, syncs the tree, transfers the conversation and opens the agent on the destination. **Uncommitted and untracked files travel too; ignored files stay behind.** Conflicting changes stop the transfer. Follow any sign-in prompts.

## Optional: Tether and wm³

Everything above works without Tether. Add it when you want to:

- **Find an earlier decision.** Tether and wm³ extract concepts and relationships from past sessions. Search across machines and follow a result back to the original exchange. With `wm-here` installed, `outcomes edit STEP_ID --concept KEY` brings that history into the next agent’s context.
- **Build your own client.** Use Tether’s HTTP API to follow chats and send work across a swarm of machines. Run `omp` or Codex chats, use Pi for individual turns, or access Claude models through `omp`.
- **Teleport a session.** Move an eligible idle `omp` chat between machines without copying logs by hand. Tether transfers the saved session between turns. Only chats in the neutral workspace can move. For project work, use **Continue on …** instead.

Tether is currently closed source. Contact **Drazen or Muness** for licensing.

## Contribute

| Working on | Start here |
| --- | --- |
| Commands and JSON output | [CLI](cli/outcomes.py) |
| Storage, Git sync and worktrees | [Core](outcomes_core/) |
| Tree, map and agent controls | [Tern plugin](tern-plugin/) |
| Session binding and the `outcome_tree` tool | [omp extension](omp-extension/) and [agent skill](omp-extension/skills/outcomes/SKILL.md) |

From the Outcomes checkout, run `python3 -m unittest discover -s tests -v`. For the reasoning behind the tree, see [Strategy & Tactics trees](https://muness.com/posts/on-s-and-t-trees/).
