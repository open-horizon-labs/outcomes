#!/usr/bin/env bash
# Click the current stage and Next without an agent. Both must warn, not silently relabel.
set -eu
plugin=$(cd "$(dirname "$0")/.." && pwd)
sandbox=$(mktemp -d)
trap 'rm -rf "$sandbox"' EXIT
export HOME="$sandbox" TERN_CONFIG_DIR="$sandbox/config" TERN_DAEMON_SOCKET="$sandbox/socket"
export OUTCOMES_STORE="$sandbox/store" OUTCOMES_CLI="$plugin/../cli/outcomes.py"
python3 "$OUTCOMES_CLI" --store "$OUTCOMES_STORE" add 'Review receipts'
for button in oc-stage-now oc-next-btn; do
    cat > "$sandbox/$button.txt" <<EOF
plugins load "$plugin"
plugins run plugin.outcomes.open
expect-node .$button
click .$button
expect-node .toast.warn
expect-node .oc-stage-now:first-child
EOF
    tern shot "$sandbox/$button.txt" --out "$sandbox/out" --theme dark --size 1440x900
done
