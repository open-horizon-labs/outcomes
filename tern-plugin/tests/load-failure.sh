#!/usr/bin/env bash
# A broken list must leave a usable panel, not a stream of plugin exceptions.
set -euo pipefail
plugin=$(cd "$(dirname "$0")/../.." && pwd)
sandbox=$(mktemp -d)
trap 'if [[ -n ${server:-} ]]; then kill "$server" 2>/dev/null || :; fi; rm -rf "$sandbox"' EXIT
export HOME="$sandbox" TERN_CONFIG_DIR="$sandbox/config" TERN_DAEMON_SOCKET="$sandbox/socket"
export OUTCOMES_STORE="$sandbox/store" OUTCOMES_CLI="$sandbox/cli.py" OUTCOMES_SESSIONS="$sandbox/sessions.json"
export REAL_CLI="$plugin/cli/outcomes.py" STENCIL_LOG_DIR="$sandbox/logs"
cd "$sandbox"
cat > "$OUTCOMES_CLI" <<'PY'
import os, sys
from pathlib import Path
os.chdir(Path(__file__).parent)
if sys.argv[-1] == 'list':
    with open('attempts', 'a') as log:
        print('list', file=log)
    if Path('invalid').exists():
        print('incomplete json')
        sys.exit(0)
    if Path('fail').exists():
        sys.exit('error: first line\r\n\tsecond line\x1b[31m\x7f')
os.execv(sys.executable, [sys.executable, '-B', os.environ['REAL_CLI'], *sys.argv[1:]])
PY
cli() { python3 -B "$REAL_CLI" "$@"; }
ctl() { tern ctl --control "$sandbox/control" "$@"; }
cli add 'First delivery' >/dev/null
touch fail
tern serve --control "$sandbox/control" --out "$sandbox" >serve.log 2>&1 &
server=$!
for _ in $(seq 100); do [[ -S $sandbox/control ]] && break; sleep 0.05; done
ctl plugins load "$plugin" >/dev/null
ctl plugins run plugin.outcomes.open >/dev/null
expect() {
    for _ in $(seq 120); do
        if ctl tree "$1" | jq -e --arg s "$2" 'any(.nodes[]; (.text // "") | contains($s))' >/dev/null; then return; fi
        ctl wait 150 >/dev/null
        sleep 0.06
    done
    ctl tree .oc-shell >&2
    grep -hE 'WARN|ERROR|failed' logs/*.log serve.log | tail -10 >&2 || :
    wc -l attempts >&2 || :
    echo "Missing $2 in $1" >&2
    exit 1
}
expect '.oc-error span' 'second line'
for _ in 1 2 3 4; do ctl wait 800 >/dev/null; done
[[ $(wc -l <attempts) == 1 ]]
rm fail
touch invalid
ctl click '.oc-error button' >/dev/null
expect '.oc-error span' 'Invalid JSON'
rm invalid
cli add 'Next delivery' >/dev/null
expect '.oc-shell *' 'Next delivery'
[[ $(wc -l <attempts) == 3 ]]
ctl tree '.oc-error' | jq -e '.count == 0' >/dev/null
if grep -F 'cx:status:' serve.log; then exit 1; fi
echo 'Multiline failure, no retry loop, manual retry, malformed JSON and revision recovery passed.'
