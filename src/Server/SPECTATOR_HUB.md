# Shared spectator hub

`spectator_hub.py` is a single service shared by every `SokuLobbiesServer`
process on the same host. Lobby processes publish complete snapshots every
three seconds to `127.0.0.1:18081`; no per-lobby configuration is required.
The hub expires a lobby after twelve seconds without a snapshot, so a crashed
lobby cannot leave stale games indefinitely.

The public API is `GET /games` and `PUT /games` on TCP/5500. Its answer is the
relay's own entries **plus** the games forwarded from Konni's public list
(`KONNI_URL`, refreshed every `KONNI_REFRESH` seconds; `--konni-url` selects
another list and `--no-konni` disables the forwarding). `--konni-only` stops the
relay publishing anything of its own: `GET /games` then returns exactly the
forwarded public list, no relay port is bound, no match is probed, and a host
that registers with `PUT /games` is acknowledged but not listed — the service is
a pure forwarder for clients that cannot reach the list themselves. Clients often cannot
reach Konni themselves, and its entries already carry the characters Konni's own
relay read; every forwarded entry is normalised to the fields the client reads,
and a match this relay already reports is never listed twice. A failed fetch only
logs and keeps serving what the relay has, so the list cannot break. It preserves
the fields consumed by the current client. Started games are assigned ports in
UDP/5501-5599. Each spectator has a separate upstream UDP socket, while the
downstream endpoint remains the same public match port. Game datagrams are
forwarded unchanged apart from the spectator-tree addresses they embed.

## Watchable games

A relay port belongs to a *room*, not to a single battle: when the next battle
(generation) of the same room starts, it inherits the port and the characters
read so far, so a client never sees the match move to another port and the
hostlist does not flicker empty between battles. A match announced by more than
one lobby snapshot is listed once, and each battle is still probed once.

A probe runs for every started game through the same relay port a client uses,
following the reference spectator implementation (th123-replay-recorder) and
the packets a real client was observed to send: HELLO, answer the host's own
HELLO with OLLEH, then send INIT_REQUEST for each known game id in turn — a
host only answers the id that matches its build — and keep that id once the
host answered. A REDIRECT is followed (the relay rewrote the child address to
one of its own ports) but only for `REDIRECT_WAIT` seconds: a host redirects a
spectator into its own tree when it has no free child slot, the child is often
behind NAT, and the client itself gives up on such a match and lets the user
pick another one.

A REDIRECT is answered with the protocol's hole punching (protocol_123.md,
PUNCH): the probe sends the peer that redirected it a HELLO whose `peer_address`
is that peer and whose `target_address` is the redirect target, which the relay
rewrites to the real addresses. The peer then sends a PUNCH carrying the probe to
the target, and the target answers OLLEH - opening its NAT - so the probe's
INIT_REQUEST reaches it. Without that step a single knock on the target is
dropped, which is why the first visit so rarely landed.

The protocol's tree (protocol_123.md) is what decides where a spectator can
attach: "the host can only have at most one child, which is the client", and
"the client can only have at most one child, which is the first spectator". A
host therefore never accepts a spectator - it always redirects it to the client,
and the first spectator slot lives on the client node. The relay follows that
redirect (measured live: a host answering `REDIRECT -> <address>` named exactly
the client player's address the lobby had reported) and, because a redirect can
name a relay in front of that player instead, it also greets the address the
lobby reported for the client (`CLIENT_GAME_PORT`, once per viewer). That extra
attempt never replaces the redirected path, and the hub does not act as a tree
node itself: it reads the characters and quits.

When the lobby also announced an IPv6 endpoint for the same match, the relay
tries it **next to** the match's own node, never instead of it: a viewer whose
current path stayed completely silent for `HELLO_FALLBACK_DELAY` /
`IPV6_FALLBACK_DELAY` also gets its HELLO and INIT_REQUEST mirrored there, and
whichever endpoint answers first is the one whose answers are relayed. Most
matches sit behind public forwarding services that only answer over IPv4, so
re-pointing a session at the announced endpoint (or swallowing the node's
REDIRECT) makes exactly those matches unwatchable; the REDIRECT is therefore
always passed through with a rewritten child address, exactly as before. The
extra IPv6 attempt still pays off for matches whose IPv4 node is silent - it is
how their characters get read. Every probe covers both questions at once:

* Characters: read from `HOST_GAME`/`GAME_MATCH` and refreshed by every later
  probe or real spectator session.
* Reachability: reaching `INIT_SUCCESS` marks the entry `verified` in
  `/games`, so a future client build can warn before connecting.

Footprint: the point is to look like one ordinary spectator, because the matches
sit behind public forwarding services (swarm and friends) that see every session
as a new peer. The service therefore runs `PROBE_WORKERS` (one) session at a
time, asks at most `MAX_MARKER_CANDIDATES` build markers - a real client asks for
its own single one - sends at most `HELLO_ATTEMPTS` greeting bursts, `MAX_INIT_SENDS`
requests and `MAX_REDIRECTS` redirect hops per session, repeats a replay request
once per `WATCH_REQUEST_INTERVAL` instead of at the game's three-frame streaming
rate, and quits the moment the characters are read. `--no-probe` serves the
hostlist and relays spectators while opening no session of its own, and
`--probe-only NAME` (repeatable) restricts probing to matches whose host or
client name contains NAME, which is how a single test subject can be probed while
everyone else is left alone, which is how
the probe's traffic can be told apart from the relay's.

Cadence: a match is probed **once**, a few seconds after it appears
(`PROBE_INITIAL_DELAY` plus a per-port spread), and only while its characters
are still unknown. The characters cannot change while the match runs, so a
match that has them - from its own probe or from a real spectator session
relayed through the hub - is never probed again, and a match that was probed
already is left alone as well. Probes run in a pool of `PROBE_WORKERS` threads.
Inside one probe the service stays quiet: two `INIT_REQUEST` per known game id,
a REDIRECT target is dropped after `REDIRECT_WAIT`, a probe that finished the
handshake but has no match data yet quits after `PROBE_MATCH_WAIT` rather than
holding the host's only spectator slot, and a QUIT ends the session right after
the characters have been read - the relay drops the session on that QUIT instead
of keeping a dead spectator alive until `VIEWER_TTL`, which otherwise made hosts
greet ghosts and left later probes with no free slot. A match a real client is
currently watching is skipped: that session carries the match data itself.

A host only answers an `INIT_REQUEST` whose 16-byte game id matches its build,
so the probe rotates through candidate ids. The known ids
(`SPECTATE_GAME_IDS`) are the backbone and are never dropped. In front of them
sit ids a live host has accepted, learned either from the lobby snapshot (the
host's own version string, which is read from the same memory the host compares
against) or from a previous probe; behind them sits a short list of unconfirmed
ids observed from real clients. Confirmed markers are also cached per host
address (`HOST_GAME_ID_TTL`), so the rest of a set skips the rotation.

The known ids are the actual netcode-mod alphabet, not a guess: that string is
read from `0x858B80` (`0x858B90` when SWR is not linked), and the mods rewrite it
so the game's byte-exact version check refuses mixed builds. Giuroll writes
`VERSION_BYTE_60`/`VERSION_BYTE_62` (`0x6b`/`0x6c`) into it and into the first
byte of every spectate `INIT_REQUEST`, older Giuroll used `0x69`/`0x6a`,
SokuRoll uses `0x64` plus a private id when SWR is not linked, vanilla uses
`0x6e`/`0x46`. Giuroll 0.6 with the 62fps rate (the common default) is the first
candidate; the first `COMMON_GAME_ID_COUNT` entries keep the full reference
window, the legacy ones only get a short one. Markers outside this table are
never guessed for: a match hosted by an unknown netcode mod is simply not
probed, which keeps the service as quiet as it is for an unreachable match.

Reachability deliberately does **not** hide entries
(`HIDE_AFTER_FAILURES = 0`). Most matches are announced through a lobby relay:
the relay answers the handshake and redirects to the host's own NAT address,
which answers neither the hub nor a client (the client reaches the host
through that same relay). Hiding every match that fails a probe therefore
empties the hostlist exactly when relays are the norm, which is worse than
showing an entry that may not connect. Set `HIDE_AFTER_FAILURES` to a positive
number to restore hiding after that many consecutive failed probes.

Matches hosted by a player running a character mod are hidden regardless: their
match data names characters outside the vanilla range (the probe also asks for
the Soku2 version with `0xD3`, which only modded hosts answer), and an
unmodified client crashes while loading the watch scene instead of failing
cleanly. Stage ids are deliberately not checked; vanilla stages go up to 38.

Deploy `spectator_hub.py` to `/opt/soku-spectator-hub/`, install the example
systemd unit, and allow public TCP/5500 and UDP/5501-5599 in both the
system and cloud firewalls. Keep UDP/18081 loopback-only. Set `--public-ip` to
the server's real public IPv4; when a cloud NAT maps a private bind address to
that IPv4, the public UDP port range must be mapped without port translation.
Start the hub before restarting lobby servers. Check `/games` from an external
client before switching the client `HostlistUrl` setting. Hostlist PUT entries
are kept for fifteen minutes; started-game entries depend on live lobby
snapshots. Existing clients with Konni hardcoded cannot use the new list.

No service deployment or firewall change is performed by merely building this
repository.
