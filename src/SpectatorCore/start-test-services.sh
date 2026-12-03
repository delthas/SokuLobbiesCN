#!/bin/sh
# Start only the dedicated test environment. Production 5500/18081 is untouched.
set -eu
base=${1:?usage: start-test-services.sh ABSOLUTE_TEST_DIRECTORY TEST_LOBBY_BINARY}
lobby=${2:?test lobby executable required}
case "$base" in /*) ;; *) echo 'absolute test directory required' >&2; exit 1;; esac
test -x "$base/build-native/SokuSpectatorCore"
test -x "$lobby"
test ! -e "$base/core.sock"
for name in spectator-native-core-test spectator-native-control-test spectator-native-lobby-6011; do
    if tmux has-session -t "$name" 2>/dev/null; then
        echo "existing session $name; refusing to replace it" >&2
        exit 1
    fi
done
for port in 5504 6011; do
    test -z "$(ss -H -lnt "sport = :$port")"
done
test -z "$(ss -H -lnu 'sport = :18082')"
tmux new-session -d -s spectator-native-core-test \
    "exec '$base/build-native/SokuSpectatorCore' --ipc '$base/core.sock' --public-ip 43.136.23.115 --first-port 5631 --last-port 5699 >> '$base/core.log' 2>&1"
tmux new-session -d -s spectator-native-control-test \
    "exec python3 -u '$base/src/Server/spectator_native_control.py' --ipc '$base/core.sock' --public-ip 43.136.23.115 --http-port 5504 --control-port 18082 --player-log /root/connect.log >> '$base/control.log' 2>&1"
tmux new-session -d -s spectator-native-lobby-6011 \
    "cd '$base' && exec env SOKU_SPECTATOR_CONTROL_PORT=18082 '$lobby' 6011 30 'TEST-Cpp-Spectator-0764' >> '$base/lobby.log' 2>&1"
echo 'test only: lobby TCP 6011, HTTP 5504, control loopback UDP 18082, relay UDP 5631-5699'
