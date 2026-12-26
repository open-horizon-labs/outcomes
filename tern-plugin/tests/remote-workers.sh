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
    snapshot = pathlib.Path.home()/'activity.json'
    if snapshot.exists():
        print(snapshot.read_text())
    else:
        print(json.dumps({'workers':{row['outcomeId']:[row]}, 'helpers':{}, 'coverage':'complete'}))
elif 'focus-worker' in sys.argv:
    (pathlib.Path.home()/'focus').write_text(' '.join(sys.argv[-3:]) + '\n')
else:
    if sys.argv[-1] == 'list' and (pathlib.Path.home()/'hold-list').exists():
        (pathlib.Path.home()/'started').write_text('ready\n')
        (pathlib.Path.home()/'release').read_text()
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
# CLI processes complete in real time; ctl wait advances only the UI clock.
expect_tree() {
    for _ in {1..40}; do
        ctl wait 100 >/dev/null
        if ctl tree "$1" | jq -e "$2" >/dev/null; then return 0; fi
    done
    ctl tree "$1" | jq -e "$2"
}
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
ctl tree .oc-remote | jq -e '[.nodes[]|select(.tag=="span")|.text]|sort|length==2 and (.[0]|contains("alpha") and contains("Check sources") and contains("Working")) and (.[1]|contains("beta") and contains("Review numbers") and contains("Activity unknown"))'
ctl tree .oc-row-note-warn | jq -e 'any(.nodes[]; .text=="1 decision")'
ctl tree .oc-wait-lbl | jq -e '.nodes[0].text=="Decision needed"'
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
ctl tree .oc-pill-btn.oc-worker | jq -e '.nodes[0].text|contains("Idle")'
ctl tree .oc-remote.oc-pill-ok | jq -e '.nodes|length==1'
ctl wait 8500
ctl tree .oc-remote | jq -e '.nodes|length==0'
ctl tree .oc-coverage | jq -e 'any(.nodes[]; .text|contains("alpha stale"))'
ctl tree .oc-pill-btn.oc-worker | jq -e '.nodes|length==1'

# No tree revision: two helpers on different leaves roll up through the closed
# branch without becoming jump targets. Unknown activity is neither idle nor green.
jq -n --arg a "$FIRST" --arg b "$SECOND" '{
    coverage:"partial", workers:{($a):[{paneId:"42",windowKey:"",sessionId:"abc",title:"Reviewer",working:null,outcomeId:$a}]},
    helpers:{($a):[{run:"sources",name:"Sources",working:true}],($b):[{run:"totals",name:"Totals",working:true}]}
}' > "$sandbox/activity.json"
ctl wait 2000
ctl expect-node .oc-helper
ctl tree .oc-helper | jq -e '[.nodes[].text]|sort==["Building: Sources · Check sources","Building: Totals · Review numbers"]'
ctl tree .oc-progress-summary | jq -e '.nodes[0].text=="0 of 3 sub-steps done · 2 working below"'
ctl tree .oc-pill-btn.oc-worker | jq -e '.nodes[0].text|contains("Check sources") and contains("Activity unknown")'
ctl tree .oc-coverage | jq -e 'any(.nodes[]; .text|contains("Local activity partial"))'
ctl tree .oc-session-check | jq -e '.nodes|length==3'

# Older workers responses can report a sighting without proving coverage.
jq 'del(.coverage)' "$sandbox/activity.json" > "$sandbox/new"
mv "$sandbox/new" "$sandbox/activity.json"
expect_tree .oc-coverage 'any(.nodes[]; .text|contains("Local coverage unknown"))'
ctl tree .oc-helper.oc-pill-ok | jq -e '.nodes|length==2'

# An unavailable local observation must not suppress helper evidence or leave
# stale check actions behind. A lost heartbeat is not completion.
jq --arg a "$FIRST" --arg b "$SECOND" '.coverage="unavailable"|.workers={}|del(.helpers[$a])|.helpers[$b][0].working=false' \
    "$sandbox/activity.json" > "$sandbox/new"
mv "$sandbox/new" "$sandbox/activity.json"
ctl wait 2000
ctl expect-node .oc-helper.oc-pill-warn
ctl tree .oc-coverage | jq -e 'any(.nodes[]; .text|contains("Local activity unavailable"))'
ctl tree .oc-progress-summary | jq -e '.nodes[0].text=="0 of 3 sub-steps done"'
ctl tree .oc-session-check | jq -e '.nodes|length==0'

# External edits must update both the selected step and collapsed branches.
python3 -B "$REAL_CLI" state "$SECOND" --stands 'Checked totals' --next 'Send invoice' --blocker 'Receipt missing'
python3 -B "$REAL_CLI" steer "$SECOND" pause 'Wait until Monday'
python3 -B "$REAL_CLI" archive "$FIRST" --status done
ctl wait 1000
ctl expect-node .oc-sec-toggle
ctl tree .oc-progress-summary | jq -e '.nodes[0].text=="1 of 3 sub-steps done"'
ctl tree .oc-row-prog | jq -e '.nodes[0].text=="1/2"'
ctl tree .oc-row-note-warn | jq -e '.nodes[0].text=="1 on hold"'
ctl tree .oc-wait-lbl | jq -e '.nodes[0].text=="On hold"'
ctl click .oc-row-title
ctl expect-node .oc-progress-warn
ctl tree .oc-progress | jq -e '[.nodes[].text]|sort==["Next: Send invoice","Paused: Wait until Monday","Stands: Checked totals","Waits on: Receipt missing"]'
ctl tree .oc-progress-summary | jq -e '.nodes[0].text=="1 of 2 sub-steps done"'
if [[ -n ${OUTCOMES_SHOT_DIR:-} ]]; then
    cp "$(ctl shot hold | jq -er .png)" "$OUTCOMES_SHOT_DIR/"
fi

# A list read started on the parent must not reset the user's new selection.
mkfifo "$sandbox/started" "$sandbox/release"
exec 4<>"$sandbox/started"
touch "$sandbox/hold-list"
python3 -B "$REAL_CLI" checkpoint "$SECOND" --session-id test --blocker 'Publish now?'
ctl wait 1000
read -r -t 4 -u 4 ready
ctl click .oc-wait-bar
ctl expect-node '.oc-card-head>.oc-pill'
ctl tree .oc-btn-warn | jq -e '.nodes|length==0'
rm "$sandbox/hold-list"
echo go > "$sandbox/release"
ctl expect-node .oc-btn-warn
ctl tree .oc-card-title | jq -e '.nodes[0].text=="Review numbers"'
ctl tree .oc-callout-text | jq -e '.nodes[0].text=="Publish now?"'
ctl tree .oc-helper | jq -e '.nodes[0].text=="Unconfirmed: Totals"'

# Saving the checkpoint answer does not release the owner's separate pause.
ctl click .oc-btn-warn
ctl click .oc-composer-input
ctl type '"Publish on Monday"'
ctl key Enter
ctl expect-node .toast.info
# The write is acknowledged before the subsequent list subprocess returns.
expect_tree .oc-btn-warn '.nodes|length==0'
ctl tree .oc-progress | jq -e 'any(.nodes[]; .text=="Paused: Wait until Monday")'
python3 -B "$REAL_CLI" --json detail "$SECOND" | jq -e '
    .outcome.status=="paused" and .outcome.stateOfPlay.blocker=="Receipt missing" and
    .outcome.coherence.latestCheckpoint.openBlocker=="" and (.pack|contains("Publish on Monday"))'

# Completions retain the selected card, not the stale hold or last heartbeat.
python3 -B "$REAL_CLI" archive "$SECOND" --status done
ctl wait 1000
ctl expect-node '.oc-card-head>.oc-pill-ok'
ctl tree .oc-card-title | jq -e '.nodes[0].text=="Review numbers"'
ctl tree .oc-helper | jq -e '.nodes|length==0'
ctl tree .oc-progress | jq -e '.nodes|length==0'
ctl tree .oc-btn-warn | jq -e '.nodes|length==0'
