#!/usr/bin/env bash
# Open agent starts here at once, asking no Tether. The step's menu beside it also lists the
# owner's other computers, in its second menu: asked about when that opens, then one that can take the step and
# one that cannot with its reason. Choosing the first starts a new agent there.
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

# Three computers' Tethers. `laptop` is this one; `server` starts chats; nobody is signed in on `attic`.
cat > "$sandbox/tether.py" <<'PY'
import json, pathlib, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
home = pathlib.Path(sys.argv[1])
chats, swarm = [], []
def member(name):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, body):
            raw = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except BrokenPipeError:
                if self.path != "/chats":
                    raise  # the initial silent discovery can outlast its client
        def do_GET(self):
            with (home / "asked").open("a") as out:
                out.write(name + " " + self.path + "\n")
            while (home / "silent").exists():  # accepts, never answers
                time.sleep(0.05)
            while name == "server" and self.path == "/accounts" and (home / "hold").exists():
                time.sleep(0.05)
            state = "missing" if name == "attic" else "local"
            self.reply({
                "/chats": {"chats": chats, "swarm": swarm},
                "/workers": {"peer": name, "workers": {"builder": "provider/verified"}},
                # `server` alone keeps copies with `cellar`, which is off.
                "/control": {"host": name, "sync": [{"peer": "cellar"}] if name == "server" else []},
                "/accounts": {"peer": name, "accounts": [{"provider": "anthropic", "state": state}]},
                "/restart": {"pending": False, "chats": 2 if name == "server" else 0},
                "/usage?provider=anthropic": {"accounts": [{"windows": [{"label": "7 days", "remaining": 0.67}]}]},
            }.get(self.path, {"accounts": []}))
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/inspect":
                return self.reply({**json.loads(body), "ttl": 30})
            with (home / "posted").open("a") as out:
                out.write(name + " " + body.decode() + "\n")
            chats.append({"id": "0a1b2c3d4e5f", "title": "Restoring filters", "state": "working",
                          "peer": name, "kind": "blank", "archived": None})
            self.reply({"id": "0a1b2c3d4e5f", "peer": name})
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    swarm.append({"name": name, "address": "127.0.0.1", "port": server.server_address[1]})
    return server
servers = [member(name) for name in ("laptop", "server", "attic")]
for extra in servers[1:]:
    threading.Thread(target=extra.serve_forever, daemon=True).start()
directory = home / ".local/share/wm3-hive"
directory.mkdir(parents=True, exist_ok=True)
(directory / "worker-directory.json").write_text(json.dumps({"peer": "server", "port": servers[1].server_address[1]}))
(home / "port.new").write_text(str(servers[0].server_address[1]))
(home / "port.new").rename(home / "port")
servers[0].serve_forever()
PY
python3 "$sandbox/tether.py" "$sandbox" &
tether=$!
until [[ -f $sandbox/port ]]; do sleep 0.05; done

export HOME="$sandbox" TERN_CONFIG_DIR="$sandbox/config" TERN_DAEMON_SOCKET="$sandbox/socket"
export OUTCOMES_SESSIONS="$sandbox/sessions.json" OUTCOMES_CLI="$sandbox/test.py" OUTCOMES_REPOS_ROOT="$sandbox/src"
export OUTCOMES_WORKTREES="$sandbox/worktrees" OUTCOMES_REGISTRY="$sandbox/registry.json"
export GIT_CONFIG_GLOBAL="$sandbox/.gitconfig" GIT_CONFIG_NOSYSTEM=1
export REAL_CLI="$plugin/cli/outcomes.py" WMMM_TETHER="http://127.0.0.1:$(<"$sandbox/port")" no_proxy=127.0.0.1
# The pane's commands are told which Tether is ours.
cat > "$OUTCOMES_CLI" <<PY
import os, sys
with open("$sandbox/cli.log", "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
os.environ.update(WMMM_TETHER="$WMMM_TETHER", TETHER_ROOT="$sandbox/.local/share/wm3-hive",
                  no_proxy="127.0.0.1", GIT_CONFIG_GLOBAL="$GIT_CONFIG_GLOBAL",
                  OUTCOMES_REPOS_ROOT="$OUTCOMES_REPOS_ROOT", OUTCOMES_WORKTREES="$OUTCOMES_WORKTREES",
                  OUTCOMES_REGISTRY="$OUTCOMES_REGISTRY")
if "--on" in sys.argv and os.path.exists("$sandbox/break"):
    sys.exit("error: the start fell over")
os.execv(sys.executable, [sys.executable, "-B", "$REAL_CLI", *sys.argv[1:]])
PY

# A project whose outcomes are published, so another computer can get the step.
git config --global user.name t
git config --global user.email t@example.com
git config --global "url.$sandbox/.insteadOf" https://example.test/
git init -q --bare -b main "$sandbox/app.git"
git clone -q https://example.test/app.git "$sandbox/src/app" 2>/dev/null
git -C "$sandbox/src/app" commit -q --allow-empty -m first
git -C "$sandbox/src/app" push -q origin HEAD:main
cli() { (cd "$sandbox/src/app" && python3 -B "$OUTCOMES_CLI" "$@"); }
cli project init > /dev/null
step=$(cli --json add 'Restore filters' --repo app:https://example.test/app.git | jq -er .outcome.id)
# A remote launch needs a recorded revision available from the published branch.
work=$(cli --json take "$step" | jq -er .folder)
git -C "$work" push -q origin HEAD
cli state "$step" --stands 'Ready to hand off' --next 'Restore filters' > /dev/null
cli project push --publish > /dev/null
export OUTCOMES_STORE=$(cli project where)

# A tern that only records the tabs it is asked for, and an omp that is never run.
real_tern=$(command -v tern)
cat > "$sandbox/tern" <<SH
#!/usr/bin/env bash
if [[ \$1 == new ]]; then printf '%s\n' "\$*" >> "$sandbox/opened"; echo '{"block": 42}'; exit 0; fi
exec "$real_tern" "\$@"
SH
printf '#!/bin/sh\n' > "$sandbox/omp"
chmod +x "$sandbox/tern" "$sandbox/omp"
export TERN_BIN="$sandbox/tern" OMP_BIN="$sandbox/omp"

ctl() { tern ctl --control "$sandbox/control" "$@"; }
tern serve --control "$sandbox/control" --out "$sandbox" > "$sandbox/serve.log" 2>&1 &
server=$!
for _ in {1..100}; do [[ -S $sandbox/control ]] && break; sleep 0.05; done
# The CLI answers in real time while the pane's clock only moves on `wait`.
await() {
    for _ in {1..100}; do
        if "$@" > /dev/null 2>&1; then return 0; fi
        ctl wait 100 > /dev/null
        sleep 0.1
    done
    echo "Timed out waiting for: $*" >&2
    text .pop >&2
    tail -12 "$sandbox/cli.log" >&2
    return 1
}
text() {
    local selector=$1
    # Tern truncates the parent node's combined text on longer machine menus.
    if [[ $selector == .pop ]]; then selector='.pop button.mi'; fi
    ctl tree "$selector" | jq -r '[.nodes[].text // empty] | join(" | ")'
}
says() { text "$1" | grep -qF "$2"; }
# The step's menu, then the second menu its agents and machines are in.
# A menu just put away or replaced is still fading: the one with this row must be the only one up.
only_menu_with() { ctl tree .pop | jq -e '.count == 1' > /dev/null && says .pop "$1"; }
pick() {
    local row
    await only_menu_with "$1"
    row=$(ctl tree '.pop button.mi' | jq -er --arg text "$1" '[.nodes[].text] | index($text) + 1')
    ctl click ".pop button.mi:nth-of-type($row)" > /dev/null
}
machines_menu() {
    ctl click .oc-btn-icon > /dev/null
    pick 'Choose agent or machine…'
    await only_menu_with Back
}
# A machine's row, by how it starts: the menu is drawn again as each machine answers.
pick_on() {
    local row
    await only_menu_with "$1"
    row=$(ctl tree '.pop button.mi' | jq -er --arg text "$1" '[.nodes[].text] | map(startswith($text)) | index(true) + 1')
    ctl click ".pop button.mi:nth-of-type($row)" > /dev/null
}
touch "$sandbox/silent"
ctl plugins load "$plugin" > /dev/null
ctl plugins run plugin.outcomes.open > /dev/null
await ctl expect-node .oc-btn-primary
shown() { ctl tree "$1" | jq -e '.count > 0' > /dev/null; }

# Open agent: an agent starts here, with every Tether silent, and none is asked about.
ctl click .oc-btn-primary > /dev/null
await test -s "$sandbox/opened"
await says .toast 'Started'
! shown .pop
! grep -qE '(^| )machines( |$)' "$sandbox/cli.log"
! grep -qE '/accounts|/restart|/usage' "$sandbox/asked"
rm "$sandbox/silent"

# The menu beside it asks no machine. Its second menu does: this computer's rows first, then
# each other one as it answers.
touch "$sandbox/hold"
ctl click .oc-btn-icon > /dev/null
await says .pop 'Choose agent or machine…'
ctl wait 300 > /dev/null
! grep -qE '(^| )machines( |$)' "$sandbox/cli.log"
pick 'Choose agent or machine…'
await says .pop 'On server — asking…'
await says .pop 'On attic — No model provider is signed in there.'
says .pop 'On server — asking…'
text .pop | grep -qE 'agent.*Start .*agent.*On attic.*On server'
! says .pop 'On laptop'
rm "$sandbox/hold"
await says .pop 'On cellar — Not connected to this Tether swarm.'
await says .pop 'On builder · work only · provider/verified via server'
await says .pop 'On server · anthropic 67% left · 2 chats working'
[[ ! -e $sandbox/posted ]]
if [[ -n ${OUTCOMES_SHOT_DIR:-} ]]; then
    cp "$(ctl shot machines | jq -er .png)" "$OUTCOMES_SHOT_DIR/"
fi

# A menu put away stays away when the answers arrive.
ctl key Escape > /dev/null
! shown .pop
touch "$sandbox/hold"
machines_menu
await says .pop 'On server — asking…'
ctl key Escape > /dev/null
rm "$sandbox/hold"
for _ in {1..10}; do ctl wait 100 > /dev/null; sleep 0.1; done
! shown .pop

machines_menu
await says .pop 'On server · anthropic 67% left'
pick_on 'On server · anthropic 67% left'
await test -s "$sandbox/posted"
await says .toast 'Started new agent on server'
[[ $(wc -l < "$sandbox/posted") -eq 1 ]]
grep -qF "server {\"kind\": \"blank\"" "$sandbox/posted"
grep -qF "\"text\": \"Restore filters: take up this step from its context pack and its state of play, on this computer.\\n[outcome:$step https://example.test/app.git]\"" "$sandbox/posted"
# The step now shows that chat, where it is and what it is doing.
ctl click .oc-details-toggle > /dev/null
await says .oc-ref 'Restoring filters'
says .oc-ref 'server'
says .oc-ref 'working'

# A start that fails without saying how stays in the pane, where it can be read.
touch "$sandbox/break"
machines_menu
await says .pop 'On server · anthropic 67% left'
pick_on 'On server · anthropic 67% left'
await says .oc-notice 'the start fell over'
says .oc-notice 'It is not known whether an agent was started on server for “Restore filters”:'
rm "$sandbox/break"

# Starting another step elsewhere leaves that notice alone. This one is not pushed yet.
cli add 'Second step' --repo app:https://example.test/app.git > /dev/null
await ctl click .oc-nav-back
await says .oc-row 'Second step'
ctl click '.oc-branch:last-child .oc-row' > /dev/null
await says .oc-card-title 'Second step'
machines_menu
await says .pop 'On server · anthropic 67% left'
pick_on 'On server · anthropic 67% left'
await says .oc-notice 'No agent was started on server for “Second step”:'
says .oc-notice 'the start fell over'
echo ok
