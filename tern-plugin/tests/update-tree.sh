#!/usr/bin/env bash
# "Update tree" asks a step's agent to record what its session did. With no agent on the
# step it is only in the menu, and choosing it says why nothing was asked. With an agent it
# sits beside the agent: pressed, it is marked as asked and the step says it is waiting, until the
# agent is told, in the words a typed /outcomes request uses.
set -euo pipefail
plugin=$(cd "$(dirname "$0")/../.." && pwd)
sandbox=$(mktemp -d)
trap 'if [[ -n ${server:-} ]]; then kill "$server" 2>/dev/null || :; fi; rm -rf "$sandbox"' EXIT
unset WMMM_TETHER
export HOME="$sandbox" TERN_CONFIG_DIR="$sandbox/config" TERN_DAEMON_SOCKET="$sandbox/socket"
export OUTCOMES_STORE="$sandbox/store" OUTCOMES_CLI="$sandbox/logged.py" OUTCOMES_SESSIONS="$sandbox/sessions.json"
export OUTCOMES_REPOS_ROOT="$sandbox/src" OUTCOMES_WORKTREES="$sandbox/worktrees" OUTCOMES_REGISTRY="$sandbox/registry.json"
export GIT_CONFIG_GLOBAL="$sandbox/gitconfig" GIT_CONFIG_NOSYSTEM=1
git config --global user.name t
git config --global user.email t@example.com
# The real CLI, every call written down. Once `agent` exists an agent is on the step: the
# pane is told of its tab, and a request is accepted as if that tab were found.
cat > "$OUTCOMES_CLI" <<PY
import json, os, sys
args = sys.argv[1:]
with open("$sandbox/cli.log", "a") as log:
    log.write(" ".join(args) + "\\n")
os.environ.pop("WMMM_TETHER", None)
os.environ["HOME"] = "$sandbox"
agent = os.path.exists("$sandbox/agent")
if args and args[-1] == "workers":
    step = open("$sandbox/step").read().strip()
    row = dict(paneId="42", windowKey="", sessionId="abc", title="Builder", working=False, outcomeId=step)
    print(json.dumps({"workers": {step: [row]} if agent else {}, "helpers": {}}))
    sys.exit(0)
if agent and "update" in args:
    args.append("--here")
os.execv(sys.executable, [sys.executable, "-B", "$plugin/cli/outcomes.py", *args])
PY
cli() { python3 -B "$OUTCOMES_CLI" "$@"; }
id=$(cli --json add 'Restore filters' | jq -er .outcome.id)
printf '%s\n' "$id" > "$sandbox/step"
request() { cli --json list --all | jq -r --arg id "$id" '[.. | objects | select(.id? == $id)][0].request.kind // "none"'; }

ctl() { tern ctl --control "$sandbox/control" "$@"; }
shown() { ctl tree "$1" | jq -e '.count > 0' > /dev/null; }
says() { ctl tree "$1" | jq -e --arg text "$2" 'any(.nodes[]; (.text // "") | contains($text))' > /dev/null; }
# The CLI runs on real time, the headless app on its own clock.
await() {
    for _ in $(seq 100); do
        if "$@" > /dev/null 2>&1; then return 0; fi
        ctl wait 100 > /dev/null
        sleep 0.1
    done
    echo "Timed out waiting for: $*" >&2
    return 1
}
shot() {
    if [[ -n ${OUTCOMES_SHOT_DIR:-} ]]; then
        cp "$(ctl shot "$1" | jq -er .png)" "$OUTCOMES_SHOT_DIR/"
    fi
}
tern serve --control "$sandbox/control" --out "$sandbox" > "$sandbox/serve.log" 2>&1 &
server=$!
for _ in $(seq 100); do [[ -S $sandbox/control ]] && break; sleep 0.1; done
ctl plugins load "$plugin" > /dev/null
ctl plugins run plugin.outcomes.open > /dev/null
await shown .oc-btn-primary

# No agent is on the step: nothing beside it to press. The menu row asks, is refused and says why.
! shown .oc-update-tree
ctl click .oc-btn-icon > /dev/null
await says '.pop button.mi' 'Update tree'
row=$(ctl tree '.pop button.mi' | jq -er '[.nodes[].text] | index("Update tree") + 1')
ctl click ".pop button.mi:nth-of-type($row)" > /dev/null
await says .toast.warn 'Tree update not requested'
grep -qE "(^| )update $id --source tern\$" "$sandbox/cli.log"
[[ $(request) == none ]]
! shown .oc-request

# An agent is on the step: the control sits beside it, ahead of the three checks.
touch "$sandbox/agent"
await shown .oc-update-tree
ctl tree '.oc-session-checks > button' | jq -e '[.nodes[].text] == ["Update tree", "Dissent", "Review", "Salvage"]' > /dev/null
! shown .oc-update-asked
# One row holds the stages, Next, the control and the three checks: it adds no line to the card.
middle() { ctl tree "$1" | jq '.nodes[0].rect | .[1] + .[3] / 2'; }
jq -ne --argjson stages "$(middle .oc-pipeline)" --argjson control "$(middle .oc-update-tree)" '($stages - $control | fabs) < 4' > /dev/null
before=$(ctl tree .oc-update-tree | jq -c '.nodes[0].rect')
shot update-tree-ready

# Pressed: it is marked as asked without moving, the step says it is waiting, and pressing again asks nothing more.
ctl click .oc-update-tree > /dev/null
await says .oc-request 'Asked the agent to bring the tree up to date. Waiting for it to pick that up.'
shown .oc-update-asked
[[ $(ctl tree .oc-update-tree | jq -c '.nodes[0].rect') == "$before" ]]
[[ $(request) == update ]]
shot update-tree-asked
asked=$(grep -cE "(^| )update $id --source tern" "$sandbox/cli.log")
ctl click .oc-update-tree > /dev/null
ctl wait 300 > /dev/null
[[ $(grep -cE "(^| )update $id --source tern" "$sandbox/cli.log") == "$asked" ]]

# The agent is told once, and the control is ready again.
told=$(cli --json due "$id" --session-id agent)
[[ $(jq -r .kind <<< "$told") == update ]]
jq -r .text <<< "$told" | grep -qF 'Use the outcomes skill (read skill://outcomes first)'
[[ $(cli --json due "$id" --session-id agent | jq -r .due) == false ]]
await eval '! shown .oc-request'
await eval '! shown .oc-update-asked'
echo ok
