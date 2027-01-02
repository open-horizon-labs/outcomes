#!/usr/bin/env bash
# A step's menu is short: what is done to the step, with its agents and its checks each in a
# second menu. Opening it asks nothing of the CLI. Copy step id answers with the id, the
# checks lose their repeated words, and Back returns to the step's menu.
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
# The real CLI on a computer with no Tether, every call written down.
cat > "$OUTCOMES_CLI" <<PY
import os, sys
with open("$sandbox/cli.log", "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
os.environ.pop("WMMM_TETHER", None)
os.environ["HOME"] = "$sandbox"
os.execv(sys.executable, [sys.executable, "-B", "$plugin/cli/outcomes.py", *sys.argv[1:]])
PY
id=$(python3 -B "$OUTCOMES_CLI" --json add 'Restore filters' | jq -er .outcome.id)

ctl() { tern ctl --control "$sandbox/control" "$@"; }
shown() { ctl tree "$1" | jq -e '.count > 0' > /dev/null; }
says() { ctl tree "$1" | jq -e --arg text "$2" 'any(.nodes[]; (.text // "") | contains($text))' > /dev/null; }
rows() { ctl tree '.pop button.mi' | jq -c '[.nodes[].text]'; }
# A menu just put away or replaced is still fading: the one with this row must be the only one up.
only_menu_with() { ctl tree .pop | jq -e --arg text "$1" '.count == 1 and (.nodes[0].text | contains($text))' > /dev/null; }
pick() {
    local row
    await only_menu_with "$1"
    row=$(ctl tree '.pop button.mi' | jq -er --arg text "$1" '[.nodes[].text] | index($text) + 1')
    ctl click ".pop button.mi:nth-of-type($row)" > /dev/null
}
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
is() { [[ $(rows) == "$1" ]]; }
tern serve --control "$sandbox/control" --out "$sandbox" > "$sandbox/serve.log" 2>&1 &
server=$!
for _ in $(seq 100); do [[ -S $sandbox/control ]] && break; sleep 0.1; done
ctl plugins load "$plugin" > /dev/null
ctl plugins run plugin.outcomes.open > /dev/null
await shown .oc-btn-primary

# Seven rows for a step with no agent, and no call made to show them.
calls=$(wc -l < "$sandbox/cli.log")
ctl click .oc-btn-icon > /dev/null
step='["Copy step id","Add sub-step","Choose agent or machine…","Check in new session…","Pause step","Mark done","Archive step"]'
await is "$step"
ctl wait 300 > /dev/null
! grep -qE '(^| )(machines|agent-tabs)( |$)' <(tail -n +"$((calls + 1))" "$sandbox/cli.log")
shot step-menu

# Copy step id: the id is what the answer shows.
pick 'Copy step id'
await says .toast 'Copied step id'
says .toast "$id"
! shown .pop

# The checks are named once, by the row that leads to them; Back returns to the step's menu.
ctl click .oc-btn-icon > /dev/null
await is "$step"
pick 'Check in new session…'
await is '["Simulate","Dissent","Review","Salvage","Back"]'
shot step-menu-checks
pick 'Back'
await is "$step"

# The agents and machines are the other second menu, and it too leads back.
pick 'Choose agent or machine…'
await says '.pop button.mi' 'Start new agent session'
says '.pop button.mi' 'Other machines need Tether · How to get it'
shot step-menu-agents
pick 'Back'
await is "$step"

# After the way there and back the menu still acts on its step, and Escape puts it away.
pick 'Pause step'
await eval '! shown .pop'
ctl click .oc-btn-icon > /dev/null
await says '.pop button.mi' 'Resume step'
ctl key Escape > /dev/null
await eval '! shown .pop'
echo ok
