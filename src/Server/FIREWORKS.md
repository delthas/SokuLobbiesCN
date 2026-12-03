# Server-controlled rooftop fireworks

Integrated from the user-provided 2026-10-21 SokuRooftop source snapshot.
Original MIT license applies. Embedded recording credits are in
`src/SokuMod/FireworkRecordingCredits.txt` (ship with the client).

Administrator/console commands:

- `/fireworks start` — begin after 2 seconds and run for 480 seconds.
- `/fireworks start 10 120` — begin after 10 seconds and run for 120 seconds.
- `/fireworks start 2h` — begin after 2 seconds and run for 2 hours.
- `/fireworks start 10 2h` — begin after 10 seconds and run for 2 hours.
- `/fireworks stop` — cancel a scheduled or active show immediately.
- `/fireworks status` — display the current sequence, UTC start/end milliseconds.

Bare numbers are seconds; use `h` for whole hours. Delay is 0–3600 seconds; duration is 1 second to 24 hours. Shows longer than 480 seconds require the updated client. State belongs to one lobby,
is not persisted across server restarts, and is sent to late joiners. Ordinary
players cannot execute these commands. Control messages use a reserved system
channel and are accepted only from server player ID zero. No new packet layout. Clients announce `/__fwcap` once per lobby session;
only capable clients receive control states, so old clients do not see control text.
Playback is server-triggered only; the original automatic/INI rehearsal trigger
is not enabled. Client clocks should be synchronized for closely aligned shows.

The effect is integrated with the mansion-hall rooftop background. Ship the
updated `assets/backgrounds/mansion_hall` and the two elevator textures with the
DLL; keep the existing background/elevator lists. Other backgrounds have no
rooftop renderer. Rendering and audio are confined to the lobby title scene.

Optional client INI section `[RooftopFireworks]`:
`Enabled=1`, `SoundEnabled=1`. Fireworks follow the game’s live SE volume,
including VolumeChanger shortcuts. The old `SoundVolume` option is ignored.
Local disable/mute takes priority over a server show.

Build verification covers native server command authorization, limits and state
serialization plus source-project particle/timeline/show-boundary regressions.
Actual in-game visuals, audio volume and GPU-driver compatibility require a
manual test. Production lobby processes have not been changed.
