---
name: outcomes
description: Put the work in this repository on the Outcomes Strategy & Tactics tree and keep it there while running the Open Horizons workflow (aim → problem → solution → execute → ship). Use when starting work in a repo that has no outcome step yet, when asked to set up or bind outcomes, when asked to flesh out, fill in, record or update the outcomes from the work in this session (also typed as /outcomes followed by a request), or whenever you run /aim, /problem-space, /problem-statement, /problem-weave, /solution-space, /execute, /ship, /dissent, /review or /salvage in a repo that is on the tree.
---

# /outcomes

The Outcomes tree records *why* a piece of work exists: every step pairs a
Strategy (what and why) with a Tactic (how), under the step it serves. The Open
Horizons skills produce exactly those answers. This skill tells you where to
write them, so the tree stays true while you work.

## The CLI

Everything goes through one command. In a session opened from the Outcomes pane
`OUTCOMES_CLI`, `OUTCOMES_STORE`, `OUTCOMES_ACTIVE_ID` and `OUTCOMES_PACK_PATH`
are already set. Otherwise the CLI sits three directories above this skill.

```sh
outcomes() { python3 "${OUTCOMES_CLI:-<this skill's directory>/../../../cli/outcomes.py}" "$@"; }
```

Add `--json` before the subcommand for machine-readable output. In omp with the
outcomes extension loaded you also have the `outcome_tree` tool (`list`,
`detail`, `add`, `edit`, `steer`, `stage`, `done`, `archive`); prefer it there.

## Where the tree lives

Each project keeps its outcomes in its own repository at `refs/outcomes/tree`,
outside branches and tags. After cloning, use `outcomes project init` to fetch
the tree explicitly. `outcomes project` says where the tree
for the repository you are in is kept. Run inside such a repository, every
`outcomes` command uses that project's tree. In a repository without a tree the
commands stop and say so; never point them at another project's tree instead.
Work in no repository goes to a private tree on this computer; when it is about
one project, run the commands from that project's folder instead.

Every change to a project's tree is also saved to a copy in `~/.outcomes/copies`.
A warning that this copy is not up to date means the change was recorded but is
only in the repository: tell the user.

- A repository with work of its own and no tree: `outcomes project init`, then
  add its top-level step.
- The user says "push", "commit and push", or asks whether the outcomes are
  saved: the tree commits itself, so pushing is `outcomes project push` (it
  merges what the remote has first). Do it together with pushing the code only
  where the remote already has the tree.
- The tree is as visible as the repository. The first push to a remote is refused
  without `--publish`. Pass it only after telling the user who will be able to
  read the notes and getting their yes. `outcomes project push --preview` prints
  what readers would newly see: read it before every push, and ask first when it
  names people, clients, machines, addresses or anything else private. Run
  `--replace-history` only when the user asks for it. In a repository that is not theirs, keep
  the tree on this computer, and keep outcomes out of commits and pull requests.

## 1. Is this repository on the tree?

```sh
echo "${OUTCOMES_ACTIVE_ID:-}"          # set: this session is already bound, skip to step 3
outcomes match-cwd "$PWD"               # prints a step id when this directory is a bound worktree
outcomes --json list --fast             # every step; look for one whose repos name this repository
```

Identify the repository with `git rev-parse --show-toplevel` and
`git remote get-url origin`; its name is the last path component.

## 2. Put it on the tree

Decide where the work belongs before creating anything:

- A step for this work already exists but lists no repository: attach it.
  ```sh
  outcomes edit STEP_ID --repo "NAME:ORIGIN:primary:/absolute/path/to/checkout"
  ```
- The work serves an existing step: nest a new step under it.
- Nothing on the tree fits: ask the user what outcome this work serves, then
  create a top-level step from their answer. Do not invent a top-level outcome.

```sh
outcomes --json add "Short outcome title" \
  --parent PARENT_ID \
  --strategy "What changes for whom, and why it matters" \
  --tactic "How we intend to get there" \
  --repo "NAME:ORIGIN:primary:/absolute/path/to/checkout"
```

Omit `--parent` for a top-level step. `--repo` repeats; later repos default to
`reach` (read for context, not changed). The returned `outcome.id` is the step
id used everywhere below.

Then bind the session so checkpoints and the stage follow it:

- omp with the outcomes extension: bind it yourself with the `outcome_tree` tool
  (`action: bind`, `id: STEP_ID`); the status line then shows `outcome:STEP_ID`.
  The user can do the same with `/outcome-bind STEP_ID`.
- In Tern, the user can instead pick this agent's tab from the step's agent menu in
  the Outcomes pane ("Use …"). The selected agent acknowledges the goal and
  next action in its own chat, after any current turn, without starting work.
  Clicking a stage asks it to run that exact skill. **Next** (`/next`) asks
  for the following stage. `outcomes stage` only records progress.
- Opening the step's agent from the Outcomes pane in Tern binds it for you and
  works in a worktree at `~/.outcomes/worktrees/STEP_ID/NAME`.
- For a worktree without opening an agent: `outcomes hydrate STEP_ID`.

## 3. Read the step before working

```sh
cat "${OUTCOMES_PACK_PATH:-/dev/null}" 2>/dev/null || outcomes pack STEP_ID
```

Where wm³ is installed, the pack also carries what was already decided about the
step's subject (the concepts linked to it or to the steps above it). When it says
none is linked and the step has a clear subject, find it with
`wm-here search '{"query": "…"}'` and link it with
`outcomes edit STEP_ID --concept KEY` without asking. Unlink a wrong one with
`--concept ""`.

The context pack holds the path from the root down to this step, its sub-steps,
its stage, earlier challenges and the latest checkpoints. Work that does not
serve the step's Strategy does not belong in this session: nest a new step or
say so.

## 4. Run the workflow and write each answer where it lives

Run the Open Horizons skill for the stage you are in, then record its result on
the step. In omp with the outcomes extension, running a stage skill adds a note
to that turn saying what the stage owes the step; the table below is the same
thing in full. Set the stage as you enter it: `outcomes stage STEP_ID STAGE`
(`next` advances one). Entering `execute` from an agent's Tern tab binds that
agent to the step, so the tree shows who is building it. Set `execute` last on
the step you are actually working on. In a bound omp session the stage also follows the
newest `.oh/*.md` session file, read at the end of each turn.

When a named `task` helper takes on building a step, put `[outcome-build:STEP_ID]`
on the first line of **that item's task text**, replacing `STEP_ID` with the
exact step being built. Keep the marker out of shared context and routine
research or review tasks. The helper's running turn shows on that step without
taking over your tab. Do not bind the helper or advance the stage to show activity.

| Skill | Stage | Record on the step |
|---|---|---|
| `/aim` | `aim` | `edit --strategy` (the behaviour change and why), `edit --invalidation` (what would show the aim was wrong) |
| `/problem-space` | `problem-space` | constraints and open questions: `steer STEP_ID note "…"` |
| `/problem-statement` | `problem-statement` | sharpen `edit --strategy` to the chosen framing |
| `/problem-weave` | `problem-weave` | one nested step per candidate tactic (`add --parent STEP_ID --disposition candidate …`), then the group that covers the parent (below) |
| `/solution-space` | `solution-space` | `edit --tactic` and `edit --pa` (why this way and not the alternatives); mark each candidate `selected`, `rejected` or `deferred` |
| `/execute` | `execute` | decisions as they are made: `steer STEP_ID steer "…"`; nest a step when the work forks |
| `/ship` | `ship` | `archive STEP_ID --status done` once it is delivered and checked: closing the step is the last act of shipping, not a question for the user |

Mark a nested step `selected` as soon as it is chosen; nothing refuses it. Four
things make the choice readable later, so add the ones you know: why it is
necessary (`--necessity`), why this way (`--pa`), what would prove it wrong
(`--invalidation`), and membership of a sufficiency group on its parent. What is
missing is counted on the step as gaps; do not hold a decision back to fill them.

```sh
outcomes sufficiency PARENT_ID GROUP_ID CHILD_ID [CHILD_ID …] \
  --claim "Together these cover the parent's strategy because …" \
  --mode all_required          # or alternatives, conditional
outcomes promote CHILD_ID --disposition selected --group GROUP_ID
```

## 5. Challenge, align, salvage: at any stage

After `/dissent`, `/review` or `/salvage`, record the verdict on the step it was
about. It then shows in the step's details and in every later context pack.

```sh
outcomes adversarial STEP_ID dissent --verdict ADJUST --summary "One sentence: what changed"
outcomes adversarial STEP_ID review  --verdict aligned --summary "…"
outcomes adversarial STEP_ID salvage --verdict restart --summary "…"
```

## 6. When you need the user

Do not guess past a decision that is theirs. Record the question; the step then
shows as waiting on a decision in the tree, at every level above it.

```sh
outcomes checkpoint STEP_ID --session-id "SESSION_ID" \
  --blocker "The decision you need, as a question" \
  --next "What you will do once it is answered"
```

With autopilot on, a recorded question also stops the run. When the user has answered, say
so in a checkpoint with no `--blocker`; that clears it and autopilot carries on after the
next stage is recorded.

## Which step the user means

The user talks to you about steps without ids: "this one", "the open one",
"close this", "pause that outcome". They mean the step open in their Outcomes
pane. Find it before you act:

```sh
outcomes showing            # prints: STEP_ID <tab> title <tab> state, stage
```

It reads the Outcomes pane beside you (same tab, else same window). One line
back: that is the step. Nothing or several lines back: say what you found and
ask which step they mean, by title; do not guess. Without a pane, "this one"
is the step this session is bound to, if any.

Then do what they asked and answer with the step's title, never the bare id,
so they can see you took the right one, and say how to undo it:

```sh
outcomes steer STEP_ID steer "Their words, as they said them"   # record the decision first
outcomes archive STEP_ID --status done      # "close", "done", "finish": stays in the tree as done
outcomes edit STEP_ID --status active       # "reopen", "open it again"
outcomes steer STEP_ID pause "Why"          # "park", "pause", "not now"
outcomes archive STEP_ID                    # "drop", "remove", "archive": hidden from the tree
```

## 7. Keep going on another machine

When the user says to keep going, continue, or move this work on or to another
machine, find the step first: the bound step (`$OUTCOMES_ACTIVE_ID`), else
`outcomes match-cwd "$PWD"`. Then run, with the machine name as they said it:

```sh
outcomes swarm continue STEP_ID --on MACHINE    # short form: outcomes continue STEP_ID --on MACHINE
```

It prints one line per thing it does: reach the machine, set it up, bring over
the tree, the work in progress and this conversation, and open the agent there
in their Tern window. Pass those lines on as they are. It is safe to run again.
When it prints a `tern remote attach` command instead of opening the agent,
give the user that command to run in Tern.

An `ask:` line means the other machine needs the user, and you are the one who
asks them. Nothing opened on their screen. Right away, say which machine it is
for and what each approval does, and give them every address and code.

Write each address out in full, exactly as the `ask:` line has it, on a line of
its own. Never put it behind words such as "this link" or "open here", and never
shorten it: where the user reads you, link text may show without its address,
and then they have nothing to open. This holds in your reply and in any question
or form tool you use to ask; in a form, put the address in its own preformatted
block. Put a code next to the address it is entered at.

    To sign MACHINE in to ChatGPT, open this address and approve:
    https://auth.openai.com/oauth/authorize?client_id=...   (the whole address)

    To let MACHINE use GitHub, open https://github.com/login/device
    and enter the code AB12-CD34

Any browser on any device works. The machine signs in by itself with logins of
its own; nothing is copied. The rest of the move does not wait for this.

A provider address is good for 5 minutes from the moment the command printed it,
and an approval only counts for the address it was made at. So ask at once, say
"within 5 minutes", and do nothing else first. If more than 5 minutes passed, or
the user comes back to it later, run `outcomes swarm sign-in MACHINE` again and
give them the new address; never send them back to an old one. A GitHub code is
good for 15 minutes.

When the user says they approved, run `outcomes swarm sign-in MACHINE` and pass
on its line. If they give you an address or a code back (a provider's last page
did not load, or showed a code), run
`outcomes swarm sign-in MACHINE --answer WHAT=TEXT`, where WHAT is the name in
the `ask:` line's `--answer` hint.

If it says the other machine keeps a different tree, nothing was combined. Ask
the user whether both are the same work; only then run it again with `--join`.

If it stops at the first line because SSH was refused, tell the user that the
one thing needed is for their SSH to get into that machine, and show the SSH
error. For any other stop, relay the line that failed; it says what to do.

To only get a machine ready, `outcomes swarm add MACHINE`. To use it from a
phone, `outcomes swarm pair MACHINE` shows a code to scan (it works once, for
10 minutes). `outcomes swarm machines` lists the machines a step can continue
on: the ones that are ready, then the user's other computers, which are set up
on first use. In Tern the same list is in each step's menu as "Continue on
MACHINE".

## 8. Bring the tree up to date from this session

When the user asks you to flesh out, fill in, record or update the outcomes for
this session, the tree must end up telling what the session set out to change
and what came of it, finished work included. Do it. Do not ask them to pick a
step or bind anything first, and do not open a tree browser.

1. Find the step the session serves (section 1). With none bound, use the step
   whose Strategy the work serves; ask only when nothing on the tree is related
   (section 2).
2. Go through the whole conversation, summaries of its earlier parts included,
   and list the outcomes it pursued: what was meant to change, for whom. One
   step per outcome, not per task, commit or command; a long session usually
   has three to eight. Work that was parked or dropped is a step too.
3. Read what is there with `outcomes --json list --all`. Where a step for an
   outcome already exists, edit it; never add a twin.
4. Write each one under the step it serves, with a Strategy (what changes and
   why) and a Tactic (how it was or will be done), then give it its true state:

   ```sh
   outcomes --json add "Short outcome title" --parent PARENT_ID --strategy "…" --tactic "…"
   outcomes steer STEP_ID note "What shows it: the commit, the check that was run"
   outcomes archive STEP_ID --status done        # delivered and checked: it stays in the tree as done
   outcomes stage STEP_ID execute                # still under way: its real stage
   outcomes steer STEP_ID pause "Why it stopped" # parked or dropped
   outcomes steer STEP_ID steer "A decision the user made, in their words"
   ```

   Mark a step done only for work the conversation shows was delivered and
   checked. Say "not checked" in a note rather than rounding up.
5. End by showing the user the part of the tree you wrote, as an indented list
   with each step's state, and say which placements or states you were unsure of.

## Rules

- A step in the wrong place is moved, never archived and recreated:
  `outcomes edit STEP_ID --parent OTHER_ID` takes everything below it along
  (`--parent ""` makes it top-level). In omp: `outcome_tree` `edit` with `parentId`.
- One step per piece of work that could be finished or dropped on its own.
  Tasks and to-dos are not steps.
- A step you suggest and the user has not said yes to is added with
  `--disposition candidate`. The pane shows it as **Proposed** with Accept, For
  later and No, and leaves it out of progress. Do not build it until it is
  accepted (`promote STEP_ID --disposition selected`, or `deferred` / `rejected`).
- Write Strategy and Tactic in plain words a reader outside the session
  understands. A title alone is not a Strategy.
- Never mark a step `done` without the evidence the stage calls for; `archive`
  refuses a dirty worktree for the same reason.
- Close a step yourself when it has shipped: pushed or merged, running where it
  runs, and checked there. Do not ask whether to close it. Say that it is closed
  and how to reopen it (`outcomes edit STEP_ID --status active`). Leave it open
  only while something still has to happen, and say what.
- Keep the tree current as you go. A stage or decision recorded at the end of
  the session is one the user could not see while it mattered.
