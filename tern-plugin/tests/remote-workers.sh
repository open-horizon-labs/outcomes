#!/usr/bin/env bash
# Exercise the actual host and PaneUI with controlled reports, not a live project.
set -euo pipefail
plugin=$(cd "$(dirname "$0")/../.." && pwd)
sandbox=$(mktemp -d)
trap 'if [[ -n ${server:-} ]]; then kill "$server" 2>/dev/null || :; fi; rm -rf "$sandbox"' EXIT
export HOME="$sandbox" TERN_CONFIG_DIR="$sandbox/config" TERN_DAEMON_SOCKET="$sandbox/socket"
export OUTCOMES_STORE="$sandbox/store" OUTCOMES_SESSIONS="$sandbox/sessions.json" OUTCOMES_CLI="$sandbox/test.py"
export REAL_CLI="$plugin/cli/outcomes.py"
add() { python3 -B "$REAL_CLI" --json add "$@" | jq -er '.id // .outcome.id'; }
root=$(add 'Test project')
parent=$(add 'Publish the report' --parent "$root")
export FIRST=$(add 'Check sources' --parent "$parent")
export SECOND=$(add 'Review numbers' --parent "$parent")
python3 -B "$REAL_CLI" checkpoint "$FIRST" --session-id test --blocker 'Approve publication?'
cat > "$OUTCOMES_CLI" <<'PY'
import json, os, pathlib, sys
if sys.argv[-1] == 'workers':
    row = dict(paneId='42', windowKey='', sessionId='abc', title='Reviewer', working=True, outcomeId=os.environ['FIRST'])
    row['working'] = not (pathlib.Path.home()/'idle').exists()
    print(json.dumps({'workers':{row['outcomeId']:[row]}, 'helpers':{}}))
elif 'focus-worker' in sys.argv:
    (pathlib.Path.home()/'focus').write_text(' '.join(sys.argv[-3:]) + '\n')
else:
    os.execv(sys.executable,[sys.executable, '-B',os.environ['REAL_CLI'],*sys.argv[1:]])
PY
mkdir -p "$sandbox/plugin/tern-plugin"
cp "$plugin/plugin.toml" "$sandbox/plugin/"
cp "$plugin/tern-plugin"/{host.luau,ui.luau,pane.css,window.luau,icon.css,icon.svg} "$sandbox/plugin/tern-plugin/"
cat >> "$sandbox/plugin/tern-plugin/window.luau" <<'LUA'
tern.command({id="test-peers",title="Test peers",run=function(cx)
    local peers={{id=1,name="alpha"},{id=2,name="beta"}}
    saved={gamma=true}
    nextInventory=tern.now()+60000
    includeDisconnected(peers)
    saved={}
    for _,peer in peers do
        local report={coverage="offline"}
        if peer.state~="offline" then
            report={coverage=if peer.id==1 then "complete" else "partial",workers={{
                paneId="42",sessionId="abc",windowKey="4",title="Reviewer",working=if peer.id==1 then true else nil,
                outcomeId=tern.getenv(if peer.id==1 then "FIRST" else "SECOND"),
            }}}
        end
        cx.hosts:send("local",{op="worker_view",panes={tostring(cx.session:focused())},peers=peers,
            slot=peer.id,machine=peer.name,report=report,started=200}):next(function() end)
        if peer.id==1 then
            cx.hosts:send("local",{op="worker_view",panes={tostring(cx.session:focused())},peers=peers,
                slot=peer.id,machine=peer.name,report={coverage="complete",workers={}},started=100}):next(function() end)
        end
    end
end})
LUA
ctl() { tern ctl --control "$sandbox/control" "$@"; }
coproc SERVER { exec tern serve --control "$sandbox/control" --out "$sandbox" 2>&1; }
server=$SERVER_PID
while read -r -t 5 line; do [[ -S $sandbox/control ]] && break; done <&"${SERVER[0]}"
ctl plugins load "$sandbox/plugin"
ctl plugins run plugin.outcomes.open
ctl expect-node .oc-mk-branch
ctl expect-node .oc-pill-btn.oc-worker
ctl plugins run plugin.outcomes.test-peers
ctl wait 1600
ctl expect-node .oc-remote
ctl click .oc-mk-branch
ctl wait 250
ctl tree .oc-remote | jq -e '[.nodes[]|select(.tag=="span")|.text]|sort|length==2 and (.[0]|contains("alpha") and contains("Check sources")) and (.[1]|contains("beta") and contains("Review numbers") and contains("?"))'
ctl tree .oc-row-note-warn | jq -e 'any(.nodes[]; .text=="1 decision")'
ctl tree .oc-coverage | jq -e 'any(.nodes[]; (.text|contains("gamma offline") and contains("beta partial")))'
if [[ -n ${OUTCOMES_SHOT_DIR:-} ]]; then
    cp "$(ctl shot mixed | jq -er .png)" "$OUTCOMES_SHOT_DIR/"
fi
ctl tree .oc-session-check | jq -e '.nodes|length==3'
# The headless clock advances on wait; CLI delivery runs on real time.
mkfifo "$sandbox/focus"
exec 3<>"$sandbox/focus"
ctl click .oc-remote
if read -r -t 0.3 -u 3 target; then echo "Unexpected remote focus: $target"; exit 1; fi
ctl click .oc-pill-btn.oc-worker
read -r -t 4 -u 3 target
[[ $target == "$FIRST 42 abc" ]]
touch "$sandbox/idle"
ctl wait 2000
ctl expect-node .oc-pill-btn.oc-worker.oc-pill-muted
ctl tree .oc-remote.oc-pill-ok | jq -e '.nodes|length==1'
ctl wait 8500
ctl tree .oc-remote | jq -e '.nodes|length==0'
ctl tree .oc-coverage | jq -e 'any(.nodes[]; .text|contains("alpha stale"))'
ctl tree .oc-pill-btn.oc-worker | jq -e '.nodes|length==1'
