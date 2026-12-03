# Connection stability refactor

This branch is an incremental, old-client-compatible refactor. It does not change
`PROTOCOL_VERSION`, the wire layout, or the gameplay/spectator UDP paths. Building
and testing it must not replace or restart a live service.

## Stage 1: server admission and observability (implemented)

Each TCP connection owns a `MessageAdmission` policy. Admission happens before
activity locks, command processing, application logging and chat broadcast. There
is no shared IP allowance, so players behind the same NAT do not consume each
other's tokens. Public chat and private messages share one bucket; escaping the
command name does not bypass its classification.

| Traffic | Sustained allowance | Initial burst | On excess |
| --- | --- | --- | --- |
| Public chat + `/msg` | 2 messages/s together | 6 | Drop this message |
| Ordinary commands, including unknown commands | 2/s | 6 | Drop this command |
| `/report` | 1 per 10s | 2 | Drop this report |
| Blacklist capability/IP queries | 2/s | 6 | Drop this query |
| Blacklist reset/entries/ready | 128/s, 128 KiB/s | 4096 packets, 8 MiB | Close only the source |
| All non-batch message attempts, including dropped ones | 64/s, 128 KiB/s | 128 packets, 256 KiB | Close only the source |

The byte cost is the actual fixed-size wire packet, not the visible text length.
These defaults live together in `MessageAdmission.hpp`. Counters and buckets last
for the TCP connection and are deliberately not reset by leaving/rejoining the
lobby on the same connection. A refill is capped at its burst size.

Normal rate rejection sends at most one bilingual warning and one diagnostic
line per connection every five seconds. It does not broadcast a warning to other
players, update activity, or disconnect a player for an ordinary brief burst.
Hard-ceiling abuse is separate from ordinary throttling. Blacklist synchronization
must not silently discard entries and then accept READY with an incomplete list;
it has an independent generous allowance, and closes its source if exhausted.

Movement, position/heartbeat, match status and machine entry/exit packets do not
use the chat buckets. Reports retain the existing accepted-report log format;
no new `[REPORT]` line is emitted for an unaccepted report. A rejected report is
explicitly reported to its sender, subject to the same notification interval.

The existing transport's send cap, partial-send handling and receive timeout
grace are retained. Diagnostics add received/sent bytes, complete packet counts,
send-queue high water mark, oldest queued packet age and maximum completed packet
handler time. `/checkconnections [id|@name]` is a server-console/local-admin command,
not a publicly accessible command. Its accepted/dropped counts cover the lifetime
of the TCP connection. A handler currently blocked has not yet contributed its
duration to the maximum; these metrics are not a deadlock detector.

## Stage 2: broadcast and backpressure (implemented)

### Ordered broadcast and bounded output

Broadcasts share immutable payloads. Stage 2 used an ordering lock for HELLO
publication; stage 4 replaces these global locks with the FIFO state owner.
Initialization remains one ordered batch before later broadcasts; match/leave
events retain the existing order and detached-player exception.

Each connection has one FIFO, capped at 4 MiB and 4096 frames. Ordinary chat has
a 128 KiB cap and all best-effort traffic is limited below 256 KiB / 3840 frames.
Control messages can evict only whole, unstarted chat/position frames. Exhausting
the remaining critical capacity still closes that genuinely overloaded connection,
not other recipients. Chat gaps are counted and the recipient is notified when
the queue recovers, at most once per five seconds.

Pure position updates coalesce by player only within a consecutive position-only
suffix. Chat, joins/leaves, moves, settings, machine events and battle-status
transitions are barriers. Frames pinned for an in-flight send, including a
zero-progress attempt, cannot be replaced or removed. Closing preserves a pinned
frame and appends KICKED after it, discarding other unsent frames. No packet is
inserted into the middle of a partially transmitted packet.

Socket writes run outside the producer mutex, using a pinned immutable frame.
Each output slice is bounded by 64 KiB / 64 calls / 2 ms; receive processing yields
after 8 complete packets or 2 ms, preserving unread buffered frames. A single
business callback can exceed that budget, but stage 4 runs it off the socket thread.

Non-chat broadcasts also need ingress protection. Independent hard ceilings are
120/s burst 240 for movement; 10/s burst 30 for position/status; 20/s burst 40 for
machine operations; 10/s burst 30 for customization; 4/s burst 12 for HELLO/leave;
and 4/s burst 12 for lobby-list PING. Only complete packets consume allowance.
Excess closes only the source and is counted as `controlDropped`; ordinary
heartbeats and match/leave events do not consume any chat tokens.

### Aggregate chat fanout

Public chat is charged by fixed packet size multiplied by recipient count. The
bulk allowance is 1536 KiB/s (768 KiB burst); a separate 512 KiB/s (512 KiB burst)
reserve is available to a sender's first message or after two seconds without an
accepted broadcast. Each sender additionally has 512 KiB/s / 512 KiB burst.
Busy senders cannot consume the quiet-sender reserve. This is bounded admission,
not a guaranteed round-robin scheduler: many abusive connections can still compete
for the reserve. Rejections notify only the source, share stage-1 notice cooldown,
and never disconnect innocent recipients. Critical events bypass chat fanout
budgets. Private messages use best-effort recipient queues, not all-player fanout.

`messages.accepted` counts stage-1 ingress acceptance; `fanoutDropped` separately
counts accepted ingress later rejected by the stage-2 broadcast budget. Queue
shedding and position coalescing have independent counters in `/checkconnections`.

### Asynchronous logs

Network callbacks enqueue completed records to a dedicated writer, with 4 MiB /
4096 records maximum plus one in-flight record (at most 16 KiB). Normal records
cannot consume the final quarter of bytes or final 1024 slots. Critical records
may evict ordinary ones, never reorder retained records. Join/disconnect and
`[REPORT]` / `*report` retain their text formats; reports use reserved capacity.
If `/report` cannot be enqueued, it returns failure instead of acknowledging it.

Linux opens an independent nonblocking stdout descriptor, leaving the original
stdout flags unchanged. The writer retries partial output without interleaving
records, blocks SIGPIPE only on its own thread, and can cancel a full-pipe wait
during bounded shutdown. Loss counters are exposed in `/checkconnections` and
`[log-overload]` summaries (at most once per five seconds after output recovers).
Logging remains best-effort, not a durable audit spool or proof of email delivery.
If the pipe stays broken or critical capacity is exhausted, losses are counted.
The Windows fallback also moves logging off receive callbacks, but its blocking
stdout shutdown behavior is not covered by the Linux pipe tests.

These changes do not prioritize past bytes already buffered by the OS/TCP, make
a broken network healthy, or remove client UI/heartbeat locking (stage 3).

## Stage 3: client transport/UI separation (implemented)

The client receive worker frames complete packets without calling game/UI code.
PONG updates a small locked lobby-list snapshot directly. Other packets enter an
owned immutable FIFO, bounded at 1024 frames / 4 MiB. Ordinary public player chat
is capped at 256 queued records and cannot consume the last 128 slots. Excess
public chat is skipped with a throttled local notice; private messages, server
messages/errors and blacklist control replies retain reliable ordering. Full
reliable ingress pauses the receiver until the game thread frees capacity or
the connection shuts down. The sender and heartbeat remain independent.

The existing global game update hook drains up to 16 events per connection under
a shared two-millisecond scheduling budget, including during battle/selection
and when chat is hidden. All player-state updates and lobby callbacks now execute
there. An individual callback cannot be preempted and may exceed that budget.
Lobby-list UI refreshes use bounded control and keyed-refresh queues, process up
to eight tasks / two milliseconds outside the queue mutex, and retain remaining
tasks for later frames. Repeated snapshots of the same lobby coalesce to the
latest data with FIFO scheduling between keys. List membership changes and all
name/count texture comparisons run on the game thread; removed entries retain
a game-thread owner until background snapshots release them. Main-server list
entries are reassembled across partial TCP reads. Join settings are refreshed
from the current customization before requesting HELLO. Chat text builds at most
two lazy messages per render with a two-ms
start budget. Hidden chat history is pruned on the game thread rather than
waiting for the next visible render; existing name/bubble texture budgets remain.

One nonblocking sender owns each lobby TCP stream. Other callers enqueue copies
without waiting for socket writes. Its FIFO is bounded at 512 KiB / 1024 frames;
partial sends resume the same frame, and overload or 60 seconds without write
progress closes that transport. Once initialized, the sender schedules a position
heartbeat once per second from a short, independently locked snapshot. It never
takes UI/player locks. Status updates, heartbeat enqueue and explicit LEAVE are
ordered together so an old heartbeat is not inserted after LEAVE. No extra
heartbeat-polling thread runs for lobby-list connections.

HELLO requests are built on the game thread. Matching OLLEH responses retain the
FIFO of requested session generations; packets from canceled lobby sessions are
ignored after leaving/rejoining the same transport. KICKED is a transport-level
terminal event and is retained even before the first OLLEH, preserving password
and handshake rejection reasons. Pending terminal errors are delivered after
earlier accepted events on the game thread, with exactly-once disconnect
notification. Menu teardown restores prior callbacks and cancels the join wait.

TCP connect uses nonblocking readiness with a six-second establishment deadline
and cancellation checks every 50 ms; DNS resolution remains OS-controlled. I/O
workers observe cancellation and join before the socket handle is closed, avoiding
descriptor-reuse races. The connect worker publishes its completed socket before
waking the sender. The receiver never dispatches a game callback during teardown.

Chat logs use a separate writer with a 2048-record / 1 MiB queue. Text and output
directory are copied, and filesystem work happens off the game/network threads.
The existing date-based text format and newline sanitization are retained. Logs
are best-effort when overloaded or when disk writes fail. Shutdown drains the
backlog for up to one second; an individual OS filesystem call can still block.

Client version is 0.7.6.2. Wire layouts and `PROTOCOL_VERSION` are unchanged, so
the optimized client remains compatible with old servers and vice versa. The
standalone `SOKULOBBIES_BUILD_CLIENT_TESTS` target covers mailbox ownership,
FIFO/capacity/cancellation, chat reserve, legacy frame sizes, real nonblocking
loopback TCP connection and asynchronous log persistence. These tests do not run
the game renderer: lobby rejoin, hosting, spectating and battle/chat interactions
still need in-game verification before release.

### Counts-only client statistics

The statistics menu now shows character portraits/names and total games only.
End-of-match accounting captures mode, character and completion state before the
original battle-manager update and records at most once per scene session. It
does not read character/deck/hand/skill objects after the original call. Card,
coin and rollback instrumentation has been removed, as have matchup, win/loss,
win-ratio and card collectors. Existing achievement unlocks remain; only game-count
requirements continue to advance from match statistics.

`stats.dat` now contains SCG1 counts with 64-bit totals and a checksum. The loader
imports a valid legacy file by summing each character's wins and losses, while
checking and discarding its old card/matchup sections. The valid original is
archived once as `stats.dat.legacy`; ordinary backup and atomic temporary-file
replacement remain. Older DLLs do not understand SCG1; a deliberate downgrade
would need the archived legacy statistics restored. `CharacterGameStatsRegression`
covers migration, counts-only roundtrip, large totals, malformed counts, duplicate
IDs, truncation and checksum failures.

## Stage 4: server state ownership (implemented)

One state executor owns lobby membership, machines, command handlers, battle-seat
and match decisions, recipient selection and admission/broadcast processing.
Connection registration/reaping, console commands and inactivity checks enter the
same FIFO. The connection-list, machine, broadcast, inactivity-decision/config and
recent-opponent global mutexes have been removed. Owner assertions reject accidental
cross-thread business dispatch. Per-connection transport/activity snapshot locks
remain. Linux socket I/O is handled by the shared epoll reactor described below;
Windows retains the per-connection transport worker.

Socket workers frame complete packets and apply the existing independent control
flood ceilings before enqueueing immutable events. Normal pending work is bounded
at 8192 tasks, 16 MiB and 256 tasks per transport, including its in-flight task.
There are 1024 additional reserved slots and 256 KiB of reserved byte accounting
for cleanup/control. Reserved work does not overtake prior events. Full ingress
retains one complete frame and pauses further reads while continuing socket
writes. It neither drops partial/protocol-critical frames nor closes an innocent
connection solely because the shared owner queue is full. Console/timer callers
wait outside the owner for reserved space if needed.
Receive timeout accounting excludes time spent deliberately pausing reads for
local state-queue backpressure; raw receive-idle diagnostics remain unchanged.

Each transport has an immutable token; each successful queued HELLO boundary has
a lobby-session generation. Leaving/rejoining on the same TCP stream is ordered,
including pipelined HELLO/leave/HELLO. Events from older generations and ordinary
events remaining after close are ignored. Machine participants are weak handles
tagged with their lobby generation, not persisted raw pointers or reusable wire
IDs. Recent-opponent lookup uses transport tokens so ID reuse cannot expose a
previous connection's context.

Close drains only its bounded output slice, then queues cleanup exactly once.
Membership cleanup finishes before publishing disconnected and reaping. Shutdown
requests closes on the owner, waits for transports outside it, clears state,
and finally drains/stops the executor. This avoids owner/transport join cycles.
Exceptions in event dispatch close only their source; the owner continues.

Announcement file reads stay on the accept/main thread and refresh a bounded
4096-byte cache every three seconds rather than blocking HELLO on disk. Spectator
JSON is built on the owner but UDP publication happens outside it. Console
responses use the bounded asynchronous log writer rather than blocking stdout on
the state owner. IP-ban parsing accepts numeric IPv4 without owner-side DNS.
Main-server registration connects have a three-second timeout and nonblocking
sends; DNS resolution remains OS-controlled outside the state owner.

`/checkconnections` additionally exposes owner pending/byte/peak counts,
backpressure and exception counts, maximum completed handler/wait time, oldest
queued age, plus connection token/session, applied/stale events and ingress
pauses. These are diagnostics, not real-time guarantees or a durable event log.
One long CPU task still delays other business tasks, but not their socket
send/receive loops. Aggregate and per-source bounds reduce this risk; sustained
production soak testing is still needed.

Wire layout and `PROTOCOL_VERSION` are unchanged. No client update, unsolicited
PING, gameplay/spectator UDP change, or stage-3 client refactor is required.
Transport timeout and inactivity/match exemptions remain separate mechanisms.

## Linux CPU optimization (implemented)

One epoll network worker handles all accepted TCP connections. Eventfd wakes it
for newly queued output, shutdown and state-queue capacity notifications. Empty
connections sleep until socket readiness or their next transport deadline;
EPOLLOUT is enabled only while output remains. Thread count therefore no longer
grows with the number of connected players on Linux.

Each ready connection retains the bounded send/receive slices described above.
The reactor processes at most 64 slices or four milliseconds before polling for
other readiness. Complete frames already buffered after a receive slice schedule
their own continuation, including when no further network bytes arrive. Partial
HELLO and other frames remain buffered. Epoll events identify immutable transport
tokens rather than reusable file descriptors. There is at most one replaceable
deadline entry per connection.

When owner ingress is full, the connection registers one capacity notification
and disables reading. Registration rechecks capacity under the queue mutex to
avoid losing a completion between a failed enqueue and registration. A socket
with neither read nor write interest is removed from epoll until explicitly
woken. Closing uses a nonblocking drain deadline of at most 250 ms, then waits for
exactly-once owner cleanup; neither wait polls or sleeps on the shared worker.

The state executor takes batches of up to 32 FIFO tasks, reuses batch storage,
and releases completed payloads before capacity accounting. Capacity callbacks
are delivered outside the queue lock. Inactivity checks build one set of valid
battle-seat transport tokens, reducing machine exemption lookup from O(players
times machines) to O(players plus machines), with the same exemption rules.

`/checkconnections` reports `Network=epoll`, active transports and cumulative
wait/event/step/signal counters. Counters should be compared over an interval;
they are not CPU percentages. Windows keeps the existing transport fallback.

## Validation

Build with `-DSOKULOBBIES_BUILD_SERVER_TESTS=ON`, then run `ctest
--output-on-failure`. Admission tests use an injected monotonic clock rather than
wall-time sleeps. Socket regressions exercise real loopback framing, concurrent
state updates, queue bounds and old-client sessions. Any load test belongs in an
isolated environment, never the production lobby. Later stages additionally need
slow-reader, disk-stall, hidden-chat, reconnect and low-frame-rate client testing.

The 50/s sustained test advances a simulated clock; it is not a minute-long
network benchmark. The 200-peer test uses real loopback TCP connections and
injects spam through the production message callback to test fanout isolation.
A separate TCP burst test covers framing, admission and subsequent heartbeat
processing. These regressions do not replace production-scale soak testing.

Stage 4 adds bounded/reserved FIFO and exception recovery, owner assertions,
transport progress during owner saturation, retained-frame application,
pipelined session generations, stale-event/machine-handle rejection, wire-ID
reuse isolation and deferred exactly-once cleanup tests. Linux sanitizer tests
must be run in a separate build directory, not by instrumenting live services.

Linux reactor regressions additionally cover idle sleep and output wakeups,
removing writable interest after draining, ingress and cleanup-reserve saturation,
receive timeout/grace deadlines, deduplicated capacity callbacks, descriptor reuse,
fragmented HELLO and buffered frame continuation. The slow-reader regression uses
two connections on the same reactor to check that one cannot block the other.

The optional `SokuLobbiesServerTests --network-benchmark` compares 200 real loopback
connections during idle, heartbeat and chat-flood loads. Its process CPU includes
the synthetic client traffic generator and reader. It is an isolated comparison,
not a prediction of production CPU, and must not run against a live lobby.

Validation on 2026-10-18: all 41 server scenarios and the blocked/broken stdout
pipe suite passed in Release and ASan/UBSan builds. A sequential 200-peer benchmark
on the same server produced the following process CPU percentages (one full core
is 100%; each workload ran for approximately three seconds):

| Workload | Stage 4 before epoll | Epoll optimization |
| --- | ---: | ---: |
| Idle | 23.98% | 0.12% |
| Heartbeat | 30.37% | 5.77% |
| Chat flood | 30.87% | 9.66% |

Benchmark process threads fell from 203 to 4. These counts include the harness;
production main-server registration and console threads can differ. Existing
production services were not replaced or restarted by validation.

## Debug builds for stability testing

Configure a separate build directory with `-DCMAKE_BUILD_TYPE=Debug`. This enables
symbols, assertions and detailed transport diagnostics even with `NOLOG=1`.
Packet records contain opcode, buffered size and transport token; grace/close
records include the timeout/queue counters. Normal asynchronous server logs are
also copied to the debug file, while detailed transport records stay out of the
console. Debug logging adds one bounded asynchronous writer and affects CPU/timing;
performance comparisons should use the Release build.

By default files are written in the process working directory as
`server-debug-<pid>.log`. Set `SOKULOBBIES_DEBUG_LOG=/absolute/path/to/file.log`
before starting the server to choose a path; its parent directory must exist.
The console prints the selected path or `OPEN FAILED` on first use. Each record
has a millisecond local timestamp. At 64 MiB the file rotates to `<path>.1`,
replacing the prior backup. Separate lobby processes should use separate paths.
File I/O runs on the logging thread, using the same bounded queue/drop policy
as ordinary logging. Debug files include normal join/chat/moderation records and
should be shared only with the intended debugging recipients.
