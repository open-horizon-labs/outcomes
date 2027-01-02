# Outcomes

Track coding-agent work by goal in a Git-backed Strategy & Tactics tree. Inside [Tern](https://build.stencil.so/tern) (free) with [`omp`](https://github.com/can1357/oh-my-pi), one pane shows which agents are running, what they need from you, and why you chose each approach. You can also wire the same tree into your own environment or pair it with our custom wm³ and Tether stack.

![Tern’s Outcomes pane showing the tree for sharing search filters: one proposed step, one step in Build, and two sub-steps underneath.](docs/tern-outcomes.png)

[Get started](#get-started) · [Create a step](#create-your-first-step) · [Work with agents](#work-with-agents) · [Share with your team](#share-with-your-team) · [Custom integrations](#custom-integrations) · [Contribute](#contribute)

## Get started

Requires [Tern](https://build.stencil.so/tern) 1.0.2 or later (free), [`omp`](https://github.com/can1357/oh-my-pi), Python 3.9+, and Git.

Install the plugin in Tern (or paste `github.com/open-horizon-labs/outcomes` into **Preferences › Plugins**):

```sh
tern plugin install github.com/open-horizon-labs/outcomes
```

On load, the plugin links the `omp` extension, installs the `outcomes` command into `~/.local/bin/outcomes`, links the `outcomes` skill, and installs missing [Open Horizons v2 skills](https://github.com/open-horizon-labs/skills/tree/v2) (all 13: **Aim** through **Ship**, plus **Simulate**, **Dissent**, **Review**, **Salvage**, **Distill**, and **Teach-OH**). Existing skills stay in place.

Open Tern’s command palette and run **Open Outcomes S&T Tree** (or start a fresh `omp` session and press **Alt+O** / run `/outcomes`).

## Create your first step

Open a Git repo in Tern and start its tree. It stays on your computer until you publish it:

```sh
outcomes project init
```

Then start `omp` and ask it to add a goal:

```text
/outcomes Add a goal to keep search filters when sharing a link, storing the filters in the URL.
```

Every step pairs a **strategy** (what changes for the user) with a **tactic** (your current approach). “People opening a shared link see the same filters” is an outcome. “Add a URL parser” and “run the tests” are tasks, even if different people do them. Keep those in the work plan. A session can end without adding anything to the tree.

From the Tern pane, click **+ New** for a top-level goal or **Add sub-step** for a distinct result that contributes to it. Switch to **Map** to zoom through branches.

Open **Outcomes S&T Tree** from an `omp` conversation to start at its bound step, even when the agent is working in another project’s folder. Without a valid binding, the folder chooses the tree. Restoring an existing pane keeps your last view.

![Map view connecting the shared-link goal to three child steps, then splitting URL restoration into reading filters and ignoring invalid prices.](docs/tern-map.png)

To sketch ideas without starting them, ask the agent to propose a step:

```text
/outcomes Propose a Copy link button under the shared-link goal. Don’t build it yet.
```

**Proposed** steps show their strategy, tactic and recorded reasons above **Accept**, **For later**, and **No**. Use **Hide S&T** to skim a branch and **Show S&T** to read it again. Neither changes your decision. Only accepted steps count toward progress. If a step ends up in the wrong place, ask the agent to move it; its sub-steps and notes go with it.

## Work with agents
![The shared-link tree with an agent working on Restore filters from the URL: the step and its goal turn green, the agent’s name sits beside the step, and the row beneath holds Play, the stages, Update tree, Dissent, Review and Salvage.](docs/tern-agent.png)


- **Launch or attach:** Click **Open agent** to start an `omp` tab in its own worktree with the step’s context pack, or pick an existing tab from **Use …** in the agent menu. Click any agent’s name in the tree to jump to its tab.
- **Run the workflow:** Stages mark where an outcome stands, not a required pipeline. Click any stage or **Next**, or **Play** for autopilot across **Aim**, **Problem**, **Solution**, and **Build** (follows forward skips, pauses if the agent reopens an earlier stage or needs your decision, and never ships by itself). Run **Simulate**, **Dissent**, **Review**, or **Salvage** at any stage: beside a step’s agent to ask that agent, or from **Check in new session…** in the step’s **···** menu to get a fresh one.
- **Consult a skill:** An agent can read a skill without starting a stage. Stage reminders come from explicit stage commands or workflow requests, not from reading a skill during a task.
- **Catch the tree up:** Agents forget to record stages, decisions and finished work. **Update tree**, beside a step's agent and in the step's **···** menu, has that agent write down what its session did, in its own chat after its current turn, without you typing there. From a terminal that is `outcomes update STEP_ID`.
- **Close it out:** Click **Wrap up** in the step’s **···** menu, where it shows once the step has an agent, to have that agent record what it learned, commit and push its changes, update the shared tree if you have published it, and mark the step done.

Questions from nested steps surface at the top of the tree:

![The Restore filters step asks whether to swap an inverted price range or ignore both prices, while the header flags one pending decision.](docs/tern-decision.png)

**Decision needed** jumps to an unanswered question. **On hold** means work is waiting, not that you need to answer. Click **Decide**, enter your answer, and save. The answer goes into the context pack and clears the question. A paused step stays paused until you choose **Resume**.

Inside `omp`, `outcome_tree` calls render inline as trees and step cards:

![Inline outcome_tree rendering in omp chat showing the tree for sharing search filters and the Restore filters step card with Goal, Approach, and sub-steps.](docs/omp-chat-outcomes.png)

In any Tern shell pane, running `outcomes` or `outcomes list` renders through a native command lens with **All** and **Active** filters, a **Decisions** filter while something is waiting on you, and one-click ID copy:

![Tern shell command lens rendering outcomes list as an interactive table with tree branches, Solution, Build, and Aim stages, Proposed and Done badges, and clickable step ID buttons.](docs/tern-lens-list.png)

In the pane, **Copy step id** at the top of a step’s **···** menu copies the same ID, for commands such as `outcomes update STEP_ID`.

### Leave a message for another agent

Use the board to give another agent a heads-up before its next action. For example, tell the other tester which tablet you're using and when it should be free. The board starts local to this installation.

```sh
outcomes board                                      # all current posts on this computer
outcomes board MY_STEP --to OTHER_STEP --post "The test tablet is in use" --ttl 30m
outcomes board MY_STEP --to OTHER_STEP --to-worker current --post "Use the new schema" --ttl 10m
outcomes board OTHER_STEP                           # incoming, sent and tree-wide posts
outcomes board OTHER_STEP --reply-to MESSAGE_ID --post "I'll use the simulator"
```

Use actual step IDs. Leave out `--to` for the whole tree. Leave out `--ttl` for a standing post; replies cannot outlive the original.

To coordinate across computers, run `outcomes board --sync` once in each project checkout **before posting**. Then reading the board pulls `refs/outcomes/board` and posting publishes immediately, independently of code and `refs/outcomes/tree`. No timer or polling is required. If publication fails, the post is saved locally. Read the board to retry rather than posting twice. `outcomes board --cached` reads offline. `outcomes board --local` stops sharing. Earlier local posts, worker-pinned posts and replies to either stay local.

**Everyone who can read the repository can read synced messages, even directed ones.** On a public project they are public. Targeting filters notifications, not access. Never post secrets. Expiry stops delivery, not access to Git history.

Workers without origin write access can use `git config outcomes.boardRemote NAME` to exchange this ref with a trusted checkout of the same project. On that checkout, enable sync first, restrict incoming Git pushes to `refs/outcomes/board`, and set `git config outcomes.boardForward true`. Run a board read before serving a Git fetch and after receiving a push to relay messages to and from origin on demand. Keep hook output separate from the Git protocol.

`--to-worker current` pins delivery to the single worker active on that step here. If there are several, use `outcomes --json workers` to identify the intended `session:SESSION_ID` or `run:RUN_ID` instead of `current`. A later replacement will not inherit the message. Use `--worker session:SESSION_ID` or `--worker run:RUN_ID` to read or reply from the CLI. Incomplete inspection stops delivery; it does not show that another machine is idle.

In `omp`, `outcome_tree board` fetches messages when you read and publishes when you post. Passive notices use only cached messages. Posting never wakes an idle agent. A reply is evidence of a response; posting isn't. Record decisions on the step, not just on the board.

## Share with your team

Each repository keeps its own tree, and nothing is shared until you publish it. `init` starts a tree, or fetches the one the remote already has:

```sh
outcomes project init
outcomes project push --preview   # print what readers would newly see; pushes nothing
outcomes project push --publish   # the first time; afterwards: outcomes project push
outcomes project pull
```

**What readers see.** Anyone who can read the repository can read what you push: steps with their strategy, tactic, notes, verdicts and state of play (where the work stands, what comes next, and the branch and commit). How your agents ran stays on your own machines: checkpoints, context packs, session and pane ids, local folders, and which machine a step continued on. Your own wording is not filtered, so read the preview.

**Updating.** Installed through Tern: `tern plugin install github.com/open-horizon-labs/outcomes --force`. Running from a checkout: `git pull`, then `tern plugin reload outcomes`.

**Upgrading from 0.6.1 or earlier.** Those versions published how your agents ran, too. If you pushed a tree with one, update every machine, then run `outcomes project push --replace-history` to leave only the current outcomes on the remote. GitHub can keep serving old commits to anyone who has their exact id.

**Several repositories.** `omp` follows the repository you are in, and each Outcomes pane shows the tree of the folder it was opened from, so panes for different repositories can sit side by side. Work outside any repository goes to a private tree on this computer. Set `OUTCOMES_STORE` to use one tree everywhere instead.

**Where trees live.** A project's tree is in its repository at `refs/outcomes/tree`, separate from code branches and tags. After every change it is also saved to `~/.outcomes/copies`: if you delete the checkout, run `outcomes project init` in a new one to bring its outcomes back, unpublished steps included.

**What a step points at.** `outcomes ref STEP_ID REF` records the chats working a step (`chat:CHAT_ID`), the GitHub issues it answers (`owner/repo#12`, the issue's address, or `#12`) and its wm³ concepts (`concept:KEY`). Only the reference is kept in the tree, and it is published with the step. `outcomes refs STEP_ID` asks Tether, wm³ and GitHub (through `gh`) what each says now, `outcomes refs --for REF` lists the steps that name one, and `outcomes unaligned` lists chats and open issues that no step points at. Nothing is written to GitHub.

When the computer holding a linked Tether chat confirms it’s working or waiting for an answer, its name and **Working** or **Needs you** appear on the step. A chat link doesn’t add a second worker to the count. Open **Details** for the reference and its latest status.

In the Outcomes pane, a step's **Details** show each reference with what its owner says now; one that could not be asked reads “not known”. **Serves no step**, at the foot of the tree, lists the chats on your Tether machines and the open issues of the steps' GitHub repositories that no step points at, each with a **Link** button for the step you are showing. It is work nothing on the tree asks for yet. Archived chats are left out, and chats appear only on a computer set up for Tether.

With both Tern plugins installed, **Outcomes** in a wm³ chat lists repositories with steps linked to that chat. Each count includes completed steps. Machine-wide and private trees appear separately. Choose a repository to open its full tree beside the chat. Click **Outcomes** again to switch trees in the same pane. With no links, choose a tree, open a step and click **Link to this step**. **Open chat** in a step’s details returns to the conversation. Neither direction assigns an agent. `outcomes --json chat-links CHAT_ID` lists these links and trees available for linking; `--store` or `OUTCOMES_STORE` restricts it to one tree.

On the chat’s own Tern machine, select an open step and click **Use this wm³ session**. This links the saved `omp` conversation without waking it or sending a message. Choose a stage, **Next**, or **Play** to resume that same session if it’s asleep. The requests and replies appear in the chat on your phone and in Tern. **Pause** cancels automatic advances, not the current turn. Autopilot waits for decisions, stops before **Ship**, and won’t wake a sleeping session on its own. Choose Ship explicitly. Resuming a saved session requires an up-to-date Tether on the chat’s owner, not a read-only copy.

**Another machine.** The tree travels with the repository: `outcomes project push` on one machine, `outcomes project init` on the other. Outcomes does not set machines up, and chats do not move between them. Work travels only when it is committed and pushed and the tree is pushed. Before you leave a step, commit and push its branch, say where it stands, and push the tree:

```sh
outcomes state STEP_ID --stands "Filters restore; price range still swaps wrongly" --next "Fix the swapped range"
outcomes project push
```

It tells you what the other machine would not get.

To update only why a step is waiting, use `outcomes state STEP_ID --blocker "Waiting for the test device"`. This keeps the existing account of the work and its recorded commits, even on a machine without a checkout. Use `--blocker ""` once resolved. Clearing the reason does not resume a paused step.

Where Tether joins your machines, choose the machine when you open the agent: **Open agent** starts one here, and **Choose agent or machine…** in the step's menu (the **···** button beside it) lists your other machines with what each says now (signed in, quota left, chats working), or why it cannot take the work. Choosing one starts a new agent there on the step; no chat moves. From a terminal that is `outcomes machines` and `outcomes launch STEP_ID --on MACHINE`. Nothing is sent until the step and its recorded commit are on the remote, and the tree is never pushed for you. Without Tether that menu has one row instead, **Other machines need Tether**, which opens what Tether adds and whom to ask for it; `outcomes machines` and `outcomes launch STEP_ID --on MACHINE` say the same.

Without Tether, open an agent on the step on the other machine. Either way the machine first brings in the tree and the branch, clones the repository if it is missing, and checks out the recorded commit. If it cannot, it says why and opens nothing. `outcomes take STEP_ID` does the same without starting an agent, and `outcomes take STEP_ID --origin URL` works from any folder.

Check `outcomes machines MACHINE --model PROVIDER/ID` without opening a chat.
For that exact choice, use `outcomes launch STEP --on MACHINE --model PROVIDER/ID`.
Outcomes asks Tether whether that machine can run the model, confirms the
model in a new chat, then checks availability again before sending the step.
A refusal can leave an
empty chat. If delivery is uncertain, inspect the reported chat before retrying.
Omit `--model` to use the machine's default.

A **work only** row is a scoped Tether worker, not a replica of your workspace.
It shows the verified model and the swarm member that checked the worker's
gateway grant and remaining quota. Only the published project URL, step ID
and model choice are sent. The worker starts a fresh agent; it needs its own
Git access to the project. If the directory is offline these rows disappear.

**A whole swarm.** Ask the coordinating agent to “continue this swarm on
MACHINE”. It records each assignment on its step, checks that all the work
can travel, and starts one coordinator through Tether. The new coordinator
reads the child packs, checks out each assignment's code and confirms which
work can resume and which must wait. A nested change such as pausing or
reassigning a worker stops a remote launch until the branch agrees with the
published tree. Publishing a pause doesn't lift it. Both machines check the
requested step and its ancestors for holds and the step itself for unanswered
questions. A held child stays visible in the coordinator's pack without
stopping unrelated assignments. Before sending, the coordinator checks each
active assignment’s recorded commits on the remote. Uncommitted changes or
a different revision in its own checkout stop the handoff. A new assignment
without a checkout or state of play can still start on the default branch.
The receiving machine also checks for conflicting local changes before
preparing code checkouts. A pack flags **No recorded commit** for
each repository missing a revision on that step. Confirm the intended code:
the remote default may not include local changes. A started chat alone isn't
a completed handoff. [Whole-swarm checklist](omp-extension/skills/outcomes/SKILL.md#when-the-user-says-move-the-whole-swarm).

## Custom integrations

Use Outcomes directly in Tern and `omp`, wire it into your own environment, or run it on our custom wm³ and Tether stack.

### Your own environment

The store is plain Git and every action is available through a headless JSON CLI (`outcomes --json list --fast`, `detail`, `pack`, `steer`, `next`; run `outcomes --help` for the full set), `/outcome-bind` and the `outcome_tree` tool inside `omp`, and `plugins.outcomes.*` for [Carly](https://build.stencil.so/tern) inside Tern. You can drive the tree from your own editor, scripts, or agent harness without being tied to our UI.

### Example custom stack: wm³ and Tether

Pairing Outcomes with our custom wm³ and Tether stack adds cross-machine memory, a choice of machine for each agent, and a dedicated memory pane inside Tern:

- **Prior decisions in context packs:** Tether and wm³ extract concepts, thoughts, and relationships across past sessions and machines. Linking a concept (`outcomes ref STEP_ID concept:KEY`, found with `wm-here`) pulls earlier decisions into the next agent’s context pack.
- **Tether HTTP API:** Build custom clients, follow chats, and dispatch `omp`, Codex, or Pi turns across machines.
- **Your machines, from a step:** Tether is what lists your other machines under **Choose agent or machine…**, starts an agent on the one you pick, and supplies the chats in a step’s references and in **Serves no step** (see [Share with your team](#share-with-your-team)).
- **wm³ pane in Tern (requires Tether):** An example of the custom Tern integrations built on this stack, sitting beside Outcomes with **Map**, **Thoughts**, and **Named things** views.

![wm³ Map view in Tern showing concept cards, solid relationship links, dashed Dreams associations, and the Price range validation detail card with related concepts, dream associations, earlier work, and Start a session.](docs/tern-wm3-map.png)

**Map** plots extracted concepts and links, overlays associative **Dreams** curves, and lets you open a fresh `omp` tab preloaded with wm³’s brief via **Start a session**.

![wm³ Thoughts view in Tern searching for “price”, listing summarized thoughts alongside full-text matches from past sessions.](docs/tern-wm3-thoughts.png)

**Thoughts** searches summarized notes and full-text matches across all sessions; open any hit to read the original exchange and start a session directly from that passage.

Tether and wm³ are closed source. Contact **Drazen or Muness** for licensing or custom integrations; Muness takes DMs on [LinkedIn](https://linkedin.com/in/muness) and [X](https://x.com/muness).

## Contribute

| Area | Path |
| --- | --- |
| CLI and JSON interface | [cli/outcomes.py](cli/outcomes.py) |
| Store, Git sync, and worktrees | [outcomes_core/](outcomes_core/) |
| Tern pane | [tern-plugin/](tern-plugin/) |
| `omp` extension and skill | [omp-extension/](omp-extension/) · [SKILL.md](omp-extension/skills/outcomes/SKILL.md) |

For local development, clone the repo and run `python3 cli/outcomes.py install` to link the Tern pane and `omp` extension directly to your checkout. Run `python3 -m unittest discover -s tests -v` to test. For the thinking behind the tree, see [Strategy & Tactics trees](https://muness.com/posts/on-s-and-t-trees/).
