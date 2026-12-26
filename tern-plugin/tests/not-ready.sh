#!/usr/bin/env bash
# Open agent on a step this computer is not ready for: the pane says it is getting ready,
# runs it once however often it is asked, keeps the reason and opens no tab. Once the
# commit is pushed the reason goes by itself, and the same button opens one.
set -euo pipefail
plugin=$(cd "$(dirname "$0")/../.." && pwd)
sandbox=$(mktemp -d)
trap 'if [[ -n ${server:-} ]]; then kill "$server" 2>/dev/null || :; fi; rm -rf "$sandbox"' EXIT
export HOME="$sandbox" TERN_CONFIG_DIR="$sandbox/config" TERN_DAEMON_SOCKET="$sandbox/socket"
export OUTCOMES_STORE="$sandbox/store" OUTCOMES_CLI="$sandbox/slow.py" OUTCOMES_SESSIONS="$sandbox/sessions.json"
export REAL_CLI="$plugin/cli/outcomes.py" LAUNCHES="$sandbox/launches"
# The real CLI, with a launch that takes long enough to be seen.
cat > "$OUTCOMES_CLI" <<'PY'
import os, sys, time
if "launch" in sys.argv:
    open(os.environ["LAUNCHES"], "a").write("launch\n")
    time.sleep(2)
os.execv(sys.executable, [sys.executable, "-B", os.environ["REAL_CLI"], *sys.argv[1:]])
PY
export OUTCOMES_REPOS_ROOT="$sandbox/src" OUTCOMES_WORKTREES="$sandbox/worktrees" OUTCOMES_REGISTRY="$sandbox/registry.json"
export GIT_CONFIG_GLOBAL="$sandbox/gitconfig" GIT_CONFIG_NOSYSTEM=1
git config --global user.name t
git config --global user.email t@example.com

# A tern that only records the tabs it is asked for.
real_tern=$(command -v tern)
cat > "$sandbox/tern" <<SH
#!/usr/bin/env bash
if [[ \$1 == new ]]; then printf '%s\n' "\$*" >> "$sandbox/opened"; echo '{"block": 42}'; exit 0; fi
exec "$real_tern" "\$@"
SH
printf '#!/bin/sh\n' > "$sandbox/omp"
chmod +x "$sandbox/tern" "$sandbox/omp"
export TERN_BIN="$sandbox/tern" OMP_BIN="$sandbox/omp"

cli() { python3 -B "$OUTCOMES_CLI" "$@"; }
git init -q --bare -b main "$sandbox/lib.git"
git clone -q "$sandbox/lib.git" "$sandbox/elsewhere/lib" 2>/dev/null
git -C "$sandbox/elsewhere/lib" commit -q --allow-empty -m first
git -C "$sandbox/elsewhere/lib" push -q origin HEAD:main
id=$(cli --json add 'Restore filters' --repo "lib:$sandbox/lib.git" | jq -er .outcome.id)

# Another computer did the work, recorded it and never pushed it.
other() {
    OUTCOMES_REPOS_ROOT="$sandbox/elsewhere" OUTCOMES_WORKTREES="$sandbox/elsewhere-worktrees" \
        OUTCOMES_REGISTRY="$sandbox/elsewhere.json" cli "$@"
}
work=$(other --json take "$id" | jq -er .folder)
git -C "$work" commit -q --allow-empty -m unpushed
other state "$id" --stands 'Filters restore' --next 'Fix the price range' > /dev/null
commit=$(git -C "$work" rev-parse HEAD)
commit=${commit:0:12}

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
ctl plugins load "$plugin"
ctl plugins run plugin.outcomes.open
# The only step there is gets the focused card.
await shown .oc-btn-primary
ctl click .oc-btn-primary
await shown .oc-preparing
says .oc-preparing 'Getting this computer ready'
ctl click .oc-btn-primary

# The reason is in the pane, and nothing was opened.
await shown .oc-refused
says .oc-refused 'was not opened'
says .oc-refused-why "$commit"
says .oc-refused-why 'git push origin'
says .oc-refused-foot "launch $id --anyway"
[[ ! -e $sandbox/opened ]]
[[ $(wc -l < "$LAUNCHES") == 1 ]]
! shown .oc-preparing
if [[ -n ${OUTCOMES_SHOT_DIR:-} ]]; then
    cp "$(ctl shot refused | jq -er .png)" "$OUTCOMES_SHOT_DIR/"
fi

# The card says where the work stands; its details add the recorded code.
says .oc-progress 'Filters restore'
says .oc-progress 'Fix the price range'
ctl click .oc-btn-subtle
await shown .oc-details
says .oc-kv 'lib on outcome/'
says .oc-kv "$commit"
says .oc-kv 'just now'
if [[ -n ${OUTCOMES_SHOT_DIR:-} ]]; then
    cp "$(ctl shot details | jq -er .png)" "$OUTCOMES_SHOT_DIR/"
fi

# A Dissent tab gets the same preparation: refused the same way, and not opened.
ctl click .oc-btn-icon
# The checks are the step menu's second menu; each row is found by what it says.
# A menu just replaced is still fading: the one with this row must be the only one up.
only_menu_with() { ctl tree .pop | jq -e --arg text "$1" '.count == 1 and (.nodes[0].text | contains($text))' > /dev/null; }
pick() {
    local row
    await only_menu_with "$1"
    row=$(ctl tree '.pop button.mi' | jq -er --arg text "$1" '[.nodes[].text] | index($text) + 1')
    ctl click ".pop button.mi:nth-of-type($row)"
}
pick 'Check in new session…'
pick 'Dissent'
dissent() { says .oc-refused 'Dissent on'; }
await dissent
says .oc-refused-foot 'run Dissent again'
[[ ! -e $sandbox/opened ]]

# Pushed: the next look finds nothing in the way, and the same button opens the tab.
git -C "$work" push -q origin "outcome/$id"
gone() { ! shown .oc-refused; }
await gone
[[ ! -e $sandbox/opened ]]
ctl click .oc-btn-primary
await test -s "$sandbox/opened"
await shown .toast
! shown .oc-refused
echo ok
