#!/usr/bin/env bash
# Exercise the real composer and proposal buttons against a disposable store.
set -euo pipefail
plugin=$(cd "$(dirname "$0")/../.." && pwd)
sandbox=$(mktemp -d)
trap 'rm -rf "$sandbox"' EXIT
export HOME="$sandbox" TERN_CONFIG_DIR="$sandbox/config" TERN_DAEMON_SOCKET="$sandbox/socket"
export OUTCOMES_CLI="$plugin/cli/outcomes.py" OUTCOMES_SESSIONS="$sandbox/sessions.json"
cli() { python3 -B "$OUTCOMES_CLI" --json "$@"; }
run() {
    cat > "$sandbox/action.txt" <<EOF
plugins load "$plugin"
plugins run plugin.outcomes.open
$(cat)
expect-node .toast.info
EOF
    tern shot "$sandbox/action.txt" --out "$sandbox/out" --theme dark --size 1440x900
}

answer() {
    export OUTCOMES_STORE="$sandbox/$1"
    local id
    id=$(cli add 'Restore filters' | jq -er .outcome.id)
    cli checkpoint "$id" --session-id test --blocker 'Which filters?' >/dev/null
    run <<EOF
expect-node .oc-btn-warn
click .oc-btn-warn
click .oc-composer-input
type "$2"
$3
EOF
    cli list --fast | jq -e --arg answer "$2" '.nodes[0] |
        .disposition == "provisional" and (.notes | length == 1) and
        (.notes[0] | .text == $answer and .stance == "steer" and .source == "tern") and
        (.coherence.latestCheckpoint | .openBlocker == "" and .lastDecision == $answer)'
    cli detail "$id" | jq -e --arg answer "$2" '.pack | contains($answer)'
}
answer save 'Ignore both prices: keep the other filters.' 'click .oc-btn-primary.oc-btn-sm'
answer enter rejected 'key Enter'

# A real proposal choice still changes disposition rather than adding a note.
export OUTCOMES_STORE="$sandbox/proposals"
root=$(cli add 'Share a search' | jq -er .outcome.id)
child=$(cli add 'Copy link' --parent "$root" --disposition candidate \
    --strategy 'Share the current filters' --tactic 'Copy a URL' \
    --necessity 'Recipients otherwise rebuild the query' --pa 'Links work in existing messages' \
    --invalidation 'Private filters leak' | jq -er .outcome.id)
cli sufficiency "$root" sharing "$child" --claim 'A link reopens the same search' --mode all_required >/dev/null
run <<EOF
expect-node ".oc-proposal .oc-reason-strategy"
expect-node ".oc-proposal .oc-reason-need"
expect-node ".oc-proposal .oc-reason-tactic"
expect-node ".oc-proposal .oc-reason-why"
expect-node ".oc-proposal .oc-reason-signal"
expect-node ".oc-proposal .oc-reason-coverage"
click .oc-reason-toggle
expect-node .oc-reason-toggle[aria-expanded=false]
click .oc-reason-toggle
expect-node ".oc-proposal .oc-reason-why"
expect-node .oc-pill-btn.oc-pill-ok
click .oc-pill-btn.oc-pill-ok
EOF
cli detail "$child" | jq -e '.outcome | .disposition == "selected" and (.notes | length == 0)'
