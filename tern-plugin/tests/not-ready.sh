#!/usr/bin/env bash
# Open agent on a step this computer is not ready for: the pane keeps the reason and no
# tab is opened. Once the commit is pushed, the same button opens one.
set -euo pipefail
plugin=$(cd "$(dirname "$0")/../.." && pwd)
sandbox=$(mktemp -d)
trap 'if [[ -n ${server:-} ]]; then kill "$server" 2>/dev/null || :; fi; rm -rf "$sandbox"' EXIT
export HOME="$sandbox" TERN_CONFIG_DIR="$sandbox/config" TERN_DAEMON_SOCKET="$sandbox/socket"
export OUTCOMES_STORE="$sandbox/store" OUTCOMES_CLI="$plugin/cli/outcomes.py" OUTCOMES_SESSIONS="$sandbox/sessions.json"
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

# The reason is in the pane, and nothing was opened.
await shown .oc-refused
# `ctl tree` cuts long text short, so each line is read by itself.
says() { ctl tree "$1" | jq -e --arg text "$2" 'any(.nodes[]; (.text // "") | contains($text))' > /dev/null; }
says .oc-refused 'was not opened'
says .oc-refused-why "$commit"
says .oc-refused-why 'git push origin'
says .oc-refused-foot "launch $id --anyway"
[[ ! -e $sandbox/opened ]]
if [[ -n ${OUTCOMES_SHOT_DIR:-} ]]; then
    cp "$(ctl shot refused | jq -er .png)" "$OUTCOMES_SHOT_DIR/"
fi

# The step's details say where the work stands.
ctl click .oc-btn-subtle
await shown .oc-details
says .oc-kv 'Filters restore'
says .oc-kv 'Fix the price range'
says .oc-kv 'lib on outcome/'
says .oc-kv "$commit"
says .oc-kv 'just now'
if [[ -n ${OUTCOMES_SHOT_DIR:-} ]]; then
    cp "$(ctl shot details | jq -er .png)" "$OUTCOMES_SHOT_DIR/"
fi

# Pushed: the reason goes and the tab opens.
git -C "$work" push -q origin "outcome/$id"
ctl click .oc-btn-primary
await test -s "$sandbox/opened"
await shown .toast
! shown .oc-refused
echo ok
