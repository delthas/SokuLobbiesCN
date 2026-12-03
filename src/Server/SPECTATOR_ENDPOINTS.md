# Optional spectator endpoints (0.7.6.4)

The normal TCP wire protocol and packet layouts are unchanged. A new client
sends `/__speccap` once after HELLO. Only a new server answers `SPECCAP1` on the
existing private control channel. An old server's exact unknown-capability
response is hidden locally; no endpoint report is sent to it. Old clients do
not receive endpoint requests.

After match creation the server privately sends `SPECREQ1 <instance-generation>`
to capable battle participants. Each reports its own allowed-spectators setting
and IPv4/IPv6 UDP endpoints through:

`/__specip <token> <allowed:0|1> <IPv4|-> <port|0> <IPv6|-> <port6|0>`

The client reads Lobby.HostIP (including an optional Swarm port) or resolves
its normal public IPv4 address, and independently reads the available IPv6
address. HostPort is the default port. Background I/O never calls setupHost or
onHostRequest, never changes Swarm, and optional lookup failures do not display
game errors. Results are discarded after leaving the machine/session.

The lobby binds reports to the authenticated connection and current match
token. Spectators, old tokens and malformed ports/addresses cannot change the
match. One endpoint set per participant/match is accepted; a subsequent privacy
opt-out is allowed but address rotation cannot induce repeated probes. These
commands are private, rate limited, not moderation log messages and do not
reset inactivity timers.

Loopback snapshots gain optional spectator_candidates and spectating_allowed
fields. Old snapshot readers ignore them. The experimental service prefers
published IPv4 and alternate IPv4 candidates before following IPv6Map, with
bounded IPv6 fallback. New candidates arriving after an initial failure may
start one new attempt; unchanged snapshots never cause periodic retesting.
Only verified replay-bearing matches are listed, and downstream viewers join
the service-owned node. Either participant's reported privacy opt-out hides
and closes the service session.

The shared protocol implementation is `spectator_protocol_hub.py` in the main
repository; `spectator_test_hub.py` remains a compatibility entry point. The
native service uses `spectator_native_control.py` and `SokuSpectatorCore`.
The older `spectator_hub.py` remains the Python rollback implementation.
Test lobby 6011 publishes to loopback 18082 and test HTTP is 5504.
Both updated lobby server and updated Hub are required for 2P candidates;
without an updated client the existing host endpoint remains usable.

## Optional ScoreTracker scores

The test `/games` API also returns `host_score`, `client_score` (nullable) and
`score_available`. Only the service monitor's current, established parent can
update scores. GAME_MATCH deck IDs >=5 are decoded as score=deckId-5 by walking
both variable-length deck records. Live 5-byte 0x21 packets contain two uint16
little-endian scores and are also forwarded to children. A new match lacking
the extension clears old scores rather than displaying an invented 0:0.
These are ScoreTracker scoreboard values, not an authenticated match result.
Updated clients display `name 1:0 name`; old/malformed/unknown score fields
fall back to the original name separator without blocking the list refresh.

## List retention between matches

The monitor must receive valid replay inputs before the first list admission.
That proven admission is then retained for the lifetime of the same live
spectator-tree connection. A new matchId resets the frame/replay validation
state but does not remove the entry or disable the public spectator entry
during character selection/loading. Existing parent heartbeat timeout, QUIT,
transport failure, discovery removal and privacy opt-out still remove it.
No unverified new session inherits admission from a previous connection.

## Publishing verified native entries to Konni

Enable `--publish-konni` together with `--verify-spectating`. After first
successful replay verification, a dedicated worker PUTs the public IPv4 relay
entry, its host profile name and the original hosting message to Konni's
`/games`. If no original message exists, a plain host/client description is used.
The body contains exactly `host`, `port`, `profile_name`, and `message`.
Session IDs are log correlation IDs, not message suffixes: earlier transient
list sightings did not establish that a unique message fixed interoperability.
`--konni-entry native` retains the original IPv4 entry mode for controlled
comparison; relay mode can also expose a verified IPv6 upstream over IPv4.
An upstream already connected through Konni is not registered back to its own
descendant. The
Konni worker does no I/O on the UDP event loop and never holds the Hub lock
during HTTP. A PUT 200 is only acceptance: a subsequent bounded GET must find
the exact submitted message, both matching native profiles and nonempty
character fields in Konni's started list. Relay mode also requires actual
replay delivery to a resolved Konni peer in this monitor session, with that
peer's UDP endpoint matching the public entry. An old
matching entry alone cannot confirm a fresh registration. This still does
not replace an independent downstream spectator test.
The session identifier is logged on the server. Pending
confirmation uses GET-only retries for up to 60 seconds, avoiding duplicate PUTs.
Confirmed registrations use GET-only visibility checks every 30 seconds;
missing or overwritten entries schedule a new PUT after five seconds. These
checks do not re-probe the game or restart its spectator connection.
Failures back off 15–300s
and stop being eligible when the game is unlisted or disconnected. A newly
established monitor session can register again. No new deletion API is assumed:
remote listing cleanup remains Konni's responsibility.

`--no-konni` disables reading/mirroring Konni, not this explicit publishing
option. `--konni-publish-url` overrides the PUT URL for isolated tests. Merely
mirroring external Konni entries never makes them eligible for publishing.

## Konni-compatible list fields

Every Hosting/Playing entry includes the 16 standard fields: `spectatable`,
`started`, `ip`, `host_name`, `host_character`, `host_country`,
`host_challonge`, `client_name`, `client_character`, `client_country`,
`client_challonge`, `ranked`, `autopunch`, `spectators`, `start`, `message`.
Score fields remain optional extensions. Original hosting messages survive
the transition to Playing and are used for Konni registration; otherwise a
short lobby-relay description is supplied. Unknown Challonge names are empty.
`start` is Unix seconds. `spectators` counts confirmed direct downstream nodes,
excluding known Konni probes; it is not a global spectator-tree census.

Konni's resolved service addresses may use its legacy spectator GUIDs when
probing our verified node. Ordinary viewers retain normal version checks,
and play-mode requests are never accepted through this compatibility path.
Registration allows 20 seconds for Konni's own UDP verification to complete.
Native CHAIN uses subtree counts: a spectator leaf reports 4, and each
additional leaf adds 3. Zero is not a flag for hiding our monitor.

The Konni-facing entry preserves the full busy-host topology: public host
gateway -> virtual 2P gateway -> established spectator node. Advertising the
spectator directly as the first player redirect confuses registration roles;
flipping INIT_SUCCESS's role bit is not a substitute for those transitions.
The virtual 2P consumes discovery locally, cannot forward traffic into the
public root, and is restricted to resolved Konni addresses. Other game viewers
retain their existing monitor-alias path. Native INIT_SUCCESS bytes are not
rewritten. Konni-facing profile names are decoded from those raw bytes with
CP932, independent of the lobby's Chinese display encoding.

`tests/spectator_live_lab.py` is an opt-in integration runner for the dedicated
test lobby: two TCP lobby clients, a busy native host/2P UDP pair, automatic
Hub-owned Konni registration and independent replay consumers. It never PUTs
directly to Konni. Repeated fresh cycles, metadata checks and a final list GET
are required; a transient entry is not a passing cycle. This tests wire behavior,
not actual game rendering or Swarm/IPv6 installations.

When the root advertises our established monitor, subsequent assisted HELLOs
are answered by that exact previously advertised child alias. They must not
be forwarded to the original game host, which is no longer the viewer's
redirecting parent. Unknown/unadvertised aliases are ignored. A successful
HTTP PUT is logged as accepted; it alone does not establish list admission.
