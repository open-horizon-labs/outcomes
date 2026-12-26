#!/usr/bin/env bash
# What a step points at, and "Serves no step", with a Tether and a `gh` of our own.
set -euo pipefail
plugin=$(cd "$(dirname "$0")/../.." && pwd)
sandbox=$(mktemp -d)
server= tether=
cleanup() {
    [[ -z $server ]] || kill "$server" 2>/dev/null || true
    [[ -z $server ]] || wait "$server" 2>/dev/null || true
    [[ -z $tether ]] || kill "$tether" 2>/dev/null || true
    rm -rf "$sandbox"
}
trap cleanup EXIT

cat > "$sandbox/tether.py" <<'PY'
import json, pathlib, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
home = pathlib.Path(sys.argv[1])
def chat(cid, title):
    state = (home / "state").read_text().strip() if (home / "state").exists() else "working"
    return {"id": cid, "title": title, "state": state, "peer": "laptop", "kind": "blank", "archived": None}
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if (home / "down").exists():
            time.sleep(60)  # accepts, never answers
            return
        body = json.dumps({"chats": [chat("111111111111", "Fixing the wake crash"), chat("333333333333", "Loose chat")]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
server.daemon_threads = True
(home / "port.new").write_text(str(server.server_address[1]))
(home / "port.new").rename(home / "port")
server.serve_forever()
PY
mkdir "$sandbox/bin"
cat > "$sandbox/bin/gh" <<'SH'
#!/bin/sh
case "$*" in
  "api repos/acme/app/issues/1") echo '{"title":"Crashes on wake","state":"open","html_url":"https://github.com/acme/app/issues/1"}';;
  "issue list "*) echo '[{"number":1,"title":"Crashes on wake","url":"u1"},{"number":2,"title":"Slow to sleep","url":"u2"}]';;
  *) echo "gh: Not Found (HTTP 404)" >&2; exit 1;;
esac
SH
printf '#!/bin/sh\necho "## Sleep and wake (wm³ concept \\`sleep\\`)"\n' > "$sandbox/bin/wm-here"
chmod +x "$sandbox/bin/gh" "$sandbox/bin/wm-here"
touch "$sandbox/down"
python3 "$sandbox/tether.py" "$sandbox" &
tether=$!
until [[ -f $sandbox/port ]]; do sleep 0.05; done

export HOME="$sandbox" TERN_CONFIG_DIR="$sandbox/config" TERN_DAEMON_SOCKET="$sandbox/socket"
export OUTCOMES_STORE="$sandbox/store" OUTCOMES_SESSIONS="$sandbox/sessions.json" OUTCOMES_CLI="$sandbox/test.py"
export REAL_CLI="$plugin/cli/outcomes.py" OUTCOMES_WM_HERE="$sandbox/bin/wm-here"
# Tern gives the pane's commands its own PATH, so the CLI is told where our `gh` is.
cat > "$OUTCOMES_CLI" <<'PY'
import os, sys
os.environ['PATH'] = os.path.join(os.path.dirname(__file__), 'bin') + os.pathsep + os.environ['PATH']
os.execv(sys.executable, [sys.executable, '-B', os.environ['REAL_CLI'], *sys.argv[1:]])
PY
export WMMM_TETHER="http://127.0.0.1:$(<"$sandbox/port")" no_proxy=127.0.0.1
cli() { python3 -B "$OUTCOMES_CLI" --json "$@"; }
step=$(cli add 'Fix the wake crash' --repo app:https://github.com/acme/app.git | jq -er .outcome.id)
cli ref "$step" '#1' chat:111111111111 concept:sleep >/dev/null

ctl() { tern ctl --control "$sandbox/control" "$@"; }
tern serve --control "$sandbox/control" --out "$sandbox" >"$sandbox/serve.log" 2>&1 &
server=$!
for _ in {1..100}; do [[ -S $sandbox/control ]] && break; sleep 0.05; done
# The CLI answers in real time while the pane's clock only moves on `wait`.
text() { ctl tree "$1" | jq -r '[.nodes[].text // empty] | join(" | ")'; }
until_text() { # SELECTOR, then fixed strings its text must hold
    local sel=$1 got= want
    shift
    for _ in {1..80}; do
        ctl wait 100 >/dev/null
        got=$(text "$sel")
        for want in "$@"; do
            [[ $got == *"$want"* ]] || { sleep 0.2; continue 2; }
        done
        return 0
    done
    echo "$sel never showed: $*  (has: $got)" >&2
    return 1
}

ctl plugins load "$plugin" >/dev/null
ctl plugins run plugin.outcomes.open >/dev/null
# A Tether that does not answer must not hold up the tree.
ctl expect-node .oc-card-title >/dev/null
until_text .oc-card-title 'Fix the wake crash'
ctl click .oc-details-toggle >/dev/null
until_text .oc-ref 'acme/app#1 · Crashes on wake' 'open' 'Sleep and wake' 'not known: Tether at'
until_text .oc-loose-head 'Serves no step' 'chats not known' '1 issue'
[[ $(text .oc-ref) != *working* ]]

# It answers again: the next reads replace "not known".
rm "$sandbox/down"
ctl wait 11000 >/dev/null
until_text .oc-ref 'Fixing the wake crash' 'working on laptop'
until_text .oc-linked-chat 'laptop · Working'
ctl tree .oc-linked-chat | jq -e '.nodes|length==1' >/dev/null
until_text .oc-loose-head '1 chat' '1 issue'
ctl tree .oc-loose-row | jq -e '.nodes|length==0' >/dev/null   # collapsed until asked
ctl click .oc-loose-head >/dev/null
until_text .oc-loose-chat 'Loose chat' 'working on laptop' 'Link'
until_text .oc-loose-issue 'acme/app#2 · Slow to sleep'
[[ $(text .oc-loose-chat) != *'Fixing the wake crash'* ]]
if [[ -n ${OUTCOMES_SHOT_DIR:-} ]]; then
    cp "$(ctl shot references | jq -er .png)" "$OUTCOMES_SHOT_DIR/"
fi

ctl click '.oc-loose-chat .oc-link-btn' >/dev/null
until_text .oc-loose-head '0 chats' '1 issue'
ctl tree .oc-loose-chat | jq -e '.nodes|length==0' >/dev/null
cli detail "$step" | jq -e '.outcome.refs | index("chat:333333333333")' >/dev/null
until_text .oc-ref 'Loose chat'
echo question > "$sandbox/state"
ctl wait 11000 >/dev/null
until_text .oc-linked-chat 'laptop · Needs you'
echo ended > "$sandbox/state"
ctl wait 11000 >/dev/null
until_text .oc-ref 'ended on laptop'
for _ in {1..40}; do
    [[ -z $(text .oc-linked-chat) ]] && break
    ctl wait 100 >/dev/null
done
ctl tree .oc-linked-chat | jq -e '.nodes|length==0' >/dev/null
# A list read long ago is not shown as how things are now.
touch "$sandbox/down"
ctl click .oc-seg-map >/dev/null
ctl wait 25000 >/dev/null
ctl click .oc-seg-outline >/dev/null
until_text .oc-loose-head 'chats: reading'
rm "$sandbox/down"
ctl wait 11000 >/dev/null
until_text .oc-loose-head '0 chats'
echo "references: ok"
