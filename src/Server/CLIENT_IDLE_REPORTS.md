# Client inactivity reports

This extension uses existing `PacketMessage` frames without changing their size,
opcodes, or the lobby protocol version. It does not require an update for all users.

The client sends `/__idlecap` once after each successful lobby HELLO. A supporting
server privately replies `IDLECAP1` on `BLOCKLIST_CONTROL_CHANNEL`, with sender ID 0.
Only after that reply does the client send `/__idle <seconds> <exempt:0|1>`.
Older servers' unknown-command replies to this specific query are hidden locally;
an unsupported server receives no periodic reports. Old clients keep the server's
existing inactivity and machine/match tracking.

Reports are sent every 10 seconds and after activity or an exemption change,
coalesced to at most once per second. Sending a chat message or user command resets
the client timer. Waiting and playing clear the timer and exempt the player;
spectating, opening the spectator list, movement, heartbeats, and private control
commands do not count as activity. Client game scenes preserve the playing
exemption even if the opponent disconnects from the lobby.

For 30 seconds after a valid report, its duration and exemption take priority over
server machine flags. The server extrapolates the duration with its monotonic
clock. It bounds the duration by the time since lobby entry or the most recent
`/startautokick`, and honors confirmed activity newer than the latest report.
Expired reports fall back to the original server rules, retaining any newer
activity established by the report. A new lobby session clears all report state.
Reports and capability queries never call `markActive` and never broadcast.

`/checkautokick [player]` adds these fields:

- `source=client|server`: the timer used for the decision.
- `clientFresh=yes|no`, `clientAge`: whether the latest report is valid and its age.
- `clientIdle`, `clientExempt`: the last raw client duration and exemption.
- `serverInactive`: the fallback server timer.

The existing `inactive`, `remaining`, and `decision` fields use the effective
source. Client reports are trusted and are intended to reduce false idle kicks,
not to resist a modified client.
