# Ratings fallback relay

Run `ratings_connect_proxy.py --port 5510 --token-file /root/soku-ratings-relay/token`
in a dedicated `ratings-relay` tmux. It is independent of lobby, spectator and
SOCKS services. Production log: `/var/log/soku-ratings-relay.log`.

Only `CONNECT soku.cleista.cc:443` is accepted. Client-to-origin TLS remains
end-to-end, including origin certificate verification and SNI. This is not a
general-purpose open proxy. HTTP CONNECT itself is not encrypted; the shared
proxy-only Basic credential can be recovered from the client and must not be
reused for any other service. The fixed destination, authentication, 48 global /
4 per-IP connection caps, request admission limits, 25-second tunnel duration,
12-second idle timeout and byte budgets bound abuse. TLS means the proxy cannot
restrict individual URL paths within the allowlisted origin.

Configure `[Lobby] RatingsRelayFallback=1` (default) in `SokuLobbies.ini`.
The client first requests the HTTPS ratings API directly. DNS/connect/timeout/
TLS-handshake/transfer failures and HTTP 502/503/504 allow one retry through the
relay. Certificate/CA-file errors, 403, 429, malformed JSON and cancellation do
not cause a fallback. Both the ratings POST and profile-alias GET use this path.
No cookies, rating response bodies or player names are logged by the relay.
The diagnostics-enabled Release DLL logs `route=direct` / `route=server-relay`.

The relay forwards TCP only: it may fix routing resets but cannot guarantee
recovery from TLS-stack incompatibility or upstream outages. The worker stays
asynchronous. Each route retains a six-second connection / fifteen-second
overall request timeout (up to thirty seconds combined).

Deployment: install the Python script and a dedicated token file (mode 0600),
matching `RatingsRelayPolicy.hpp`. Never reuse the private SOCKS credentials.
Allow TCP 5510 in the cloud firewall. Stop only `ratings-relay` to disable the
server component; existing clients keep their normal direct path. tmux does not
automatically restart the service after a server reboot.
