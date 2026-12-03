# Local match/deck archive

The C++ core emits an event after a GAME_MATCH has been followed by valid,
nonempty replay input for that match. It does not simulate battle results or
save replay files, scores, IP addresses or machine identifiers.

IPC command 4 takes a little-endian boot ID and acknowledged event sequence.
The reply contains boot ID, cumulative lost-event count and up to 32 framed
events. Existing status/control commands are unchanged. Events are retained
after game removal until acknowledged. The 2048-event ring is bounded; overflow
is logged by the core and stored in the archive's `gaps` table. A core restart
loses unacknowledged in-memory events. A control-plane restart does not. This is
best-effort observed-game coverage, not a guaranteed complete match history.

`spectator_archive.py` runs separately, commits SQLite transactions before
acknowledgement, and resumes its cursor after restart. Duplicate deliveries use
`UNIQUE(boot,event)`. A match ordinal uses changing match metadata/seed/match ID,
not just the wrapping one-byte match ID. Score-only deck-ID changes are ignored.
Names are stored both as raw bytes and UTF-8/GBK/CP932 decoding candidates. A
candidate equal to the lobby name is preferred; otherwise decoding is heuristic.
Imported Konni entries without a native spectator session are not archived.

Run alongside the core/control plane:

```
python3 -u spectator_archive.py --ipc /path/core.sock \
  --state-file /path/spectator-state.sqlite3 --database /path/match-history.sqlite3
python3 -u checkrep_local.py --database /path/match-history.sqlite3 \
  --config /root/checkrep.py
```

The existing checkrep file supplies deck rules, remarks and SMTP configuration;
it is imported without running its external HTTP poller. Records with fewer
than 20 cards on either side or missing profiles remain incomplete and do not
trigger alerts. Rules retain the existing exact character + sorted-deck match.
The monitor stores a cursor and durable outbox in the same database. Failed
emails retry after five minutes. SMTP success followed by a process crash before
the sent flag commits can produce a duplicate email; stable Message-ID assists
deduplication but cannot guarantee exactly-once mail delivery.

Production deployed 2026-11-03:

- Directory: `/root/soku-spectator-live-0764`
- Database: `match-history.sqlite3`, permissions 0600, WAL enabled.
- tmux: `spectator-archive`, `checkrep-local`.
- Logs: `/var/log/soku-match-archive.log`, `/var/log/checkrep-local.log`.
- Pre-upgrade backup: `backups/20261103T144522Z-before-match-archive`.

For a live database backup use Python SQLite's backup API; do not copy only the
main file while WAL writes are active. Stopping the archive/monitor does not
stop spectator forwarding. Rolling back the core needs a coordinated core and
control-plane restart and briefly interrupts spectators. Existing clients and
lobby servers do not require updates. tmux does not imply boot-time autostart.
