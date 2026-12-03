# Soku UDP proxy (experimental)

This private Mod displays an ON/OFF window. ON starts an elevated x64 helper
that uses the signed WinDivert driver to intercept IPv4 UDP originating from
the `th123.exe` process. The helper authenticates to the configured SOCKS5
server, sends captured datagrams to the private relay at `10.0.8.10:10800`,
and reinjects relayed responses with their original peer source addresses.
The server relay sends and receives public UDP on port `10800`. OFF stops the
helper and restores the game's ordinary network path. Closing the window
minimizes it; switch before connecting to a match or spectator target.

Files beside the Mod DLL:

- `SokuUdpProxyHelper.exe` (x64; built from `helper/`)
- `WinDivert.dll` and `WinDivert64.sys` from the official WinDivert 2.2.2-A
  binary distribution, plus its license notice
- private `SokuSpectatorSocks.ini` containing SOCKS5 username/password

The server runs `udp_relay_server.py` as `soku-udp-proxy.service`. Its UDP
port 10800 must be reachable publicly. The client authenticates to Dante on
TCP/1080; the relay sees only Dante's private egress address. Do not commit
the populated INI. Credentials and game payloads are not written to logs.
Helper diagnostics are written to `SokuUdpProxyHelper.log` beside the DLL.

This is not yet a validated privacy or leak-proof firewall. The helper uses
WinDivert FLOW events plus Windows UDP ownership tables to associate packets
with the game. Unclassified packets can currently pass unchanged; IPv6 game
UDP is dropped while ON because the server has no public IPv6. Local loopback
traffic and UDP from separate processes such as `swarm.exe` are outside the
game-process filter. Verify a complete live spectator/player session and
independent packet capture before relying on this proxy.
