#!/usr/bin/env bash
# Where Tether is not set up there are no other machines to list. The step's menu for agents
# and machines says so in one row, without asking the CLI about machines; choosing it shows what Tether gives and
# whom to ask for it, and that goes away when dismissed.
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
python3 -B "$OUTCOMES_CLI" --json add 'Restore filters' > /dev/null

ctl() { tern ctl --control "$sandbox/control" "$@"; }
shown() { ctl tree "$1" | jq -e '.count > 0' > /dev/null; }
# `ctl tree` cuts long text short, so each line is read by itself.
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
# The only step there is gets the focused card.
await shown .oc-btn-primary

ctl click .oc-btn-icon > /dev/null
await says .pop 'Choose agent or machine…'
row=$(ctl tree '.pop button.mi' | jq -er '[.nodes[].text] | index("Choose agent or machine…") + 1')
ctl click ".pop button.mi:nth-of-type($row)" > /dev/null
# The menu it takes the place of is still fading when the second one is drawn.
second_menu() { ctl tree .pop | jq -e '.count == 1 and (.nodes[0].text | contains("Back"))' > /dev/null; }
await second_menu
says .pop 'Other machines need Tether · How to get it'
! says .pop 'On '
! grep -qE '(^| )machines( |$)' "$sandbox/cli.log"
! shown .oc-notice
if [[ -n ${OUTCOMES_SHOT_DIR:-} ]]; then
    cp "$(ctl shot tether-help-menu | jq -er .png)" "$OUTCOMES_SHOT_DIR/"
fi

ctl click '.pop button.mi:nth-of-type(3)' > /dev/null
await says .oc-notice 'Starting an agent on another machine needs Tether, which is not set up on this computer.'
says '.oc-notice p' 'With Tether your computers work as one'
says '.oc-notice p' 'DM Muness on LinkedIn'
! grep -qE '(^| )launch( |$)' "$sandbox/cli.log"
if [[ -n ${OUTCOMES_SHOT_DIR:-} ]]; then
    cp "$(ctl shot tether-help-notice | jq -er .png)" "$OUTCOMES_SHOT_DIR/"
fi

ctl click '.oc-notice button' > /dev/null
await eval '! shown .oc-notice'
echo ok
