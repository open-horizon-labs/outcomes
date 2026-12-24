#!/usr/bin/env bash
# "Bring tree up to date" in a step's menu asks the step's agent to record what its session
# did. With no agent it says so and writes nothing. Once asked, the step shows it is waiting
# until the agent is told, and the agent is told to use the outcomes skill.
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
# The real CLI, every call written down.
cat > "$OUTCOMES_CLI" <<PY
import os, sys
with open("$sandbox/cli.log", "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
os.environ.pop("WMMM_TETHER", None)
os.environ["HOME"] = "$sandbox"
os.execv(sys.executable, [sys.executable, "-B", "$plugin/cli/outcomes.py", *sys.argv[1:]])
PY
cli() { python3 -B "$OUTCOMES_CLI" "$@"; }
id=$(cli --json add 'Restore filters' | jq -er .outcome.id)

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
tern serve --control "$sandbox/control" --out "$sandbox" > "$sandbox/serve.log" 2>&1 &
server=$!
for _ in $(seq 100); do [[ -S $sandbox/control ]] && break; sleep 0.1; done
ctl plugins load "$plugin" > /dev/null
ctl plugins run plugin.outcomes.open > /dev/null
await shown .oc-btn-primary

# No agent is on the step: the row is there, and choosing it asks, is refused and says why.
ctl click .oc-btn-icon > /dev/null
await says '.pop button.mi' 'Bring tree up to date'
row=$(ctl tree '.pop button.mi' | jq -er '[.nodes[].text] | index("Bring tree up to date") + 1')
if [[ -n ${OUTCOMES_SHOT_DIR:-} ]]; then
    cp "$(ctl shot update-tree-menu | jq -er .png)" "$OUTCOMES_SHOT_DIR/"
fi
ctl click ".pop button.mi:nth-of-type($row)" > /dev/null
await says .toast.warn 'Tree update not requested'
grep -qE "(^| )update $id --source tern\$" "$sandbox/cli.log"
[[ $(cli --json list --all | jq -r --arg id "$id" '[.. | objects | select(.id? == $id)][0].request // "none"') == none ]]
! shown .oc-request

# Asked where an agent is (here as the agent itself would): the step shows it is waiting.
cli update "$id" --here > /dev/null
await says .oc-request 'Asked the agent to bring the tree up to date. Waiting for it to pick that up.'
if [[ -n ${OUTCOMES_SHOT_DIR:-} ]]; then
    cp "$(ctl shot update-tree-waiting | jq -er .png)" "$OUTCOMES_SHOT_DIR/"
fi

# The agent is told once, in the words a typed /outcomes request uses, and the note goes.
told=$(cli --json due "$id" --session-id agent)
[[ $(jq -r .kind <<< "$told") == update ]]
jq -r .text <<< "$told" | grep -qF 'Use the outcomes skill (read skill://outcomes first)'
[[ $(cli --json due "$id" --session-id agent | jq -r .due) == false ]]
await eval '! shown .oc-request'
echo ok
