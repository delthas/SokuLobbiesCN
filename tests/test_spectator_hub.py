import importlib.util
import json
import selectors
import select
import socket
import threading
import time
import unittest
from pathlib import Path


MODULE = Path(__file__).resolve().parents[1] / "src" / "Server" / "spectator_hub.py"
SPEC = importlib.util.spec_from_file_location("spectator_hub", MODULE)
hub_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hub_module)


def free_udp_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def free_udp_range(count):
    for _ in range(100):
        first = free_udp_port()
        if first + count > 65535:
            continue
        sockets = []
        try:
            for port in range(first, first + count):
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sockets.append(sock)
                sock.bind(("127.0.0.1", port))
            return first
        except OSError:
            pass
        finally:
            for sock in sockets:
                sock.close()
    raise RuntimeError("No free consecutive UDP ports")


class SpectatorHubTest(unittest.TestCase):
    def test_put_requires_bearer_token(self):
        self.assertFalse(hub_module.authorized_put(None))
        self.assertFalse(hub_module.authorized_put("Bearer wrong"))
        self.assertTrue(hub_module.authorized_put("Bearer " + hub_module.PUT_TOKEN))

    def setUp(self):
        self.control_port = free_udp_port()
        self.relay_port = free_udp_port()
        self.hub = hub_module.Hub("127.0.0.1", "43.136.23.115", 0,
                                  self.control_port, self.relay_port, self.relay_port,
                                  allow_private_targets=True)

    def tearDown(self):
        for key in list(self.hub.games):
            self.hub.close_game(key)
        self.hub.selector.unregister(self.hub.control)
        self.hub.control.close()
        self.hub.selector.close()

    def publish(self, lobby, instance, games):
        payload = json.dumps(dict(lobby=lobby, instance=instance, games=games)).encode()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(payload, ("127.0.0.1", self.control_port))
        self.assertTrue(select.select([self.hub.control], [], [], 1)[0])
        self.hub.receive_control()

    def test_game_ids_are_learned_and_successful_ids_are_prioritized(self):
        learned = bytes.fromhex("11223344556677889900aabbccddeeff")
        self.hub.learn_game_id(learned)
        # An unconfirmed id is only a hint: it never displaces a known id.
        self.assertEqual([], [item for item in self.hub.spectate_game_ids if item == learned])
        self.assertEqual(learned, self.hub.hint_game_ids[0])
        # Once a host accepts it, that id comes first (before the seeds).
        self.hub.learn_game_id(learned, accepted=True)
        self.assertEqual(learned, self.hub.spectate_game_ids[0])
        self.assertNotIn(learned, self.hub.hint_game_ids)
        self.hub.learn_game_id(bytes(16))
        self.assertNotIn(bytes(16), self.hub.spectate_game_ids)
        self.assertNotIn(bytes(16), self.hub.hint_game_ids)

    def test_learned_ids_cannot_push_the_known_ids_out(self):
        # Any client can send an INIT_REQUEST with an arbitrary id through the
        # relay; that must never cost the probe its known candidates.
        for index in range(hub_module.MAX_HINT_GAME_IDS * 10):
            self.hub.learn_game_id(bytes([index]) +
                                   bytes.fromhex("0102030405060708090a0b0c0d0e0f"))
        for seed in hub_module.SPECTATE_GAME_IDS:
            self.assertIn(seed, self.hub.spectate_game_ids)
        self.assertLessEqual(len(self.hub.hint_game_ids), hub_module.MAX_HINT_GAME_IDS)
        # ... and a host that answers a known id is still identified.
        host_port = free_udp_port()
        host = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host.bind(("127.0.0.1", host_port))
        host.settimeout(0.2)
        # a real client asks for its own build only, so a probe asks at most
        # MAX_MARKER_CANDIDATES markers: use one inside that set
        accepted = hub_module.SPECTATE_GAME_IDS[1]
        self.publish(6002, 100, [dict(machine=1, generation=1, host="127.0.0.1", port=host_port,
                                      host_name="Host", client_name="Guest")])
        stop = threading.Event()

        def pump():
            while not stop.is_set():
                for ready, _ in self.hub.selector.select(timeout=0.05):
                    kind, *details = ready.data
                    with self.hub.lock:
                        if kind == "listener":
                            self.hub.receive_viewer(details[0], details[1])
                        elif kind == "upstream":
                            self.hub.receive_upstream(details[0], details[1], details[2])

        def fake_host():
            while not stop.is_set():
                try:
                    data, address = host.recvfrom(4096)
                except socket.timeout:
                    continue
                if data[0] == 0x01:
                    host.sendto(b"\x03", address)
                elif data[0] == 0x05 and data[1:17] == accepted:
                    host.sendto(bytes([0x06]) + bytes(80), address)
                    host.sendto(bytes([hub_module.HOST_GAME, hub_module.GAME_MATCH]) +
                                bytes([9, 2, 23, 20]) + bytes(40) + b"\x00" +
                                bytes([5, 1, 30, 20]) + bytes(40) + b"\x00" +
                                bytes([17, 16, 1, 2, 3, 4, 48]), address)

        threads = [threading.Thread(target=pump, daemon=True),
                   threading.Thread(target=fake_host, daemon=True)]
        for thread in threads:
            thread.start()
        try:
            characters, reachable, incompatible = self.hub.probe_characters(self.relay_port)
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=2)
            host.close()
        self.assertEqual("", incompatible)
        self.assertTrue(reachable)
        self.assertEqual(("suika", "youmu"), characters)

    def test_default_marker_is_giuroll_62fps(self):
        # Giuroll 0.6 with the 62fps rollback rate is the default build in the
        # wild, so it must be the first candidate of every probe.
        self.assertEqual(bytes([0x6C]) + hub_module.NOROLL_ID_SUFFIX,
                         hub_module.SPECTATE_GAME_IDS[0])
        seen = self._run_gated_probe(0x06)
        self.assertEqual(hub_module.SPECTATE_GAME_IDS[0], seen[0])

    def test_known_build_markers_cover_the_netcode_mods(self):
        # Giuroll stamps its rollback rate into the first byte of the vanilla
        # id (VERSION_BYTE_60/62 = 0x6b/0x6c in its source), older Giuroll used
        # 0x69/0x6a, SokuRoll uses 0x64 plus a private id when SWR is not
        # linked. All of them belong in the rotation, not in the blind scan.
        markers = {game_id[0] for game_id in hub_module.SPECTATE_GAME_IDS}
        for byte in (0x64, 0x69, 0x6A, 0x6B, 0x6C, 0x6E):
            self.assertIn(byte, markers)
        self.assertIn(bytes.fromhex("6F53D529FAC96018859C21E27136709F"),
                      hub_module.SPECTATE_GAME_IDS)
        self.assertIn(bytes.fromhex("46C967C8ACF2444DB8B1ECDED4D5404A"),
                      hub_module.SPECTATE_GAME_IDS)
        self.assertTrue(all(game_id[1:] == hub_module.NOROLL_ID_SUFFIX
                            for game_id in hub_module.SPECTATE_GAME_IDS
                            if game_id[0] in (0x64, 0x69, 0x6A, 0x6B, 0x6C, 0x6E)))

    def _run_gated_probe(self, reply, greet=True):
        """Probe a host that greets us (or not) and then ignores the ids, quickly."""
        host_port = free_udp_port()
        host = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host.bind(("127.0.0.1", host_port))
        host.settimeout(0.2)
        seen = []
        self.publish(6002, 100, [dict(machine=1, generation=1, host="127.0.0.1", port=host_port,
                                      host_name="Host", client_name="Guest")])
        stop = threading.Event()

        def pump():
            while not stop.is_set():
                for ready, _ in self.hub.selector.select(timeout=0.05):
                    kind, *details = ready.data
                    with self.hub.lock:
                        if kind == "listener":
                            self.hub.receive_viewer(details[0], details[1])
                        elif kind == "upstream":
                            self.hub.receive_upstream(details[0], details[1], details[2])

        def fake_host():
            first = True
            while not stop.is_set():
                try:
                    data, address = host.recvfrom(4096)
                except socket.timeout:
                    continue
                if data[0] == 0x01:
                    if greet:
                        host.sendto(b"\x03", address)
                elif data[0] == 0x05:
                    seen.append(data[1:17])
                    if reply and first:
                        first = False
                        host.sendto(bytes([reply]) + bytes(80) if reply == 0x06 else
                                    bytes([reply]) + bytes(4), address)

        threads = [threading.Thread(target=pump, daemon=True),
                   threading.Thread(target=fake_host, daemon=True)]
        for thread in threads:
            thread.start()
        saved = (hub_module.PROBE_WAIT, hub_module.INIT_GAME_ID_WAIT, hub_module.HINT_ID_WAIT)
        hub_module.PROBE_WAIT, hub_module.INIT_GAME_ID_WAIT = 0.2, 0.05
        hub_module.HINT_ID_WAIT = 0.02
        try:
            self.hub.probe_characters(self.relay_port)
        finally:
            hub_module.PROBE_WAIT, hub_module.INIT_GAME_ID_WAIT, hub_module.HINT_ID_WAIT = saved
            stop.set()
            for thread in threads:
                thread.join(timeout=2)
            host.close()
        return seen

    def test_probe_does_not_scan_a_host_that_ignores_the_id_check(self):
        # The scan is only for a host that greeted us and then ignored every
        # known id. A host that answers INIT_ERROR has matched the build marker
        # (the game checks the id before refusing the request), so there is
        # nothing to scan for.
        seen = self._run_gated_probe(0x07)
        self.assertLessEqual(len(set(seen)), len(hub_module.SPECTATE_GAME_IDS) + 1)
        self.assertTrue(any(game_id in hub_module.SPECTATE_GAME_IDS for game_id in seen))

    def test_probe_does_not_scan_without_a_greeting(self):
        # A silent or NAT'ed host never answers, so scanning would only add
        # hundreds of useless packets to a match that cannot be watched anyway.
        seen = self._run_gated_probe(None, greet=False)
        self.assertEqual([], seen)

    def test_host_marker_is_remembered_for_later_matches(self):
        # A host that plays a whole set only pays discovery once: the accepted
        # marker is cached per host address.
        marker = bytes([0xA7]) + hub_module.NOROLL_ID_SUFFIX
        self.hub.remember_host_game_id("203.0.113.7", marker)
        self.assertEqual(marker, self.hub.host_game_id("203.0.113.7"))
        self.assertIsNone(self.hub.host_game_id("203.0.113.8"))
        self.assertIsNone(self.hub.host_game_id(""))
        hub_module.HOST_GAME_ID_TTL = 0
        try:
            self.assertIsNone(self.hub.host_game_id("203.0.113.7"))
        finally:
            hub_module.HOST_GAME_ID_TTL = 6 * 3600

    def test_snapshots_share_list_and_remove_stale_matches(self):
        game = dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                    host_name="甲", client_name="乙")
        self.publish(6002, 100, [game])
        self.publish(6005, 200, [dict(game, machine=2)])
        # One configured relay port means the second lobby remains queued.
        self.assertEqual(1, len(self.hub.games))
        self.assertEqual("甲", self.hub.list_games()[0]["host_name"])
        self.publish(6002, 100, [])
        self.assertEqual(1, len(self.hub.games))
        self.assertEqual(6005, next(iter(self.hub.games))[0])

    def test_a_new_battle_keeps_the_room_relay_port(self):
        # A set is a sequence of battles (generations) between the same players.
        # The relay port belongs to the room, so the client never sees the match
        # move to another port when the next battle starts.
        game = dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                    host_name="Host", client_name="Guest")
        self.publish(6002, 100, [game])
        key = next(iter(self.hub.games))
        port = self.hub.games[key]["port"]
        self.hub.record_probe_result(key, ("reimu", "marisa"), True)
        self.publish(6002, 100, [dict(game, generation=2)])
        self.assertEqual(1, len(self.hub.games))
        new_key = next(iter(self.hub.games))
        self.assertEqual(2, new_key[3])
        self.assertEqual(port, self.hub.games[new_key]["port"])
        # the characters of the previous battle are kept as the starting value,
        # and the new battle still gets its one probe
        self.assertEqual(("reimu", "marisa"),
                         (self.hub.games[new_key]["host_character"],
                          self.hub.games[new_key]["client_character"]))
        self.assertFalse(self.hub.games[new_key]["probe_done"])
        self.assertEqual(0, self.hub.games[new_key]["probe_attempts"])

    def test_the_same_match_is_listed_once(self):
        # Two lobby snapshots can announce the same match (two lobbies, or a
        # lobby that restarted): it must not occupy two relay ports.
        game = dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                    host_name="Host", client_name="Guest")
        self.publish(6002, 100, [game])
        self.publish(6005, 200, [game])
        self.assertEqual(1, len(self.hub.games))
        self.assertEqual(1, len([g for g in self.hub.list_games() if g.get("started")]))

    def test_match_generation_replaces_old_relay(self):
        game = dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                    host_name="Host", client_name="Guest")
        self.publish(6002, 100, [game])
        self.publish(6002, 100, [dict(game, generation=2)])
        self.assertEqual(2, next(iter(self.hub.games))[3])

    def test_snapshot_carries_the_hosts_exact_game_id(self):
        game_id = "11223344556677889900aabbccddeeff"
        self.publish(6002, 100, [dict(machine=1, generation=1,
            host="8.8.8.8", port=10800, host_name="Host", client_name="Guest",
            game_id=game_id)])
        self.assertEqual(bytes.fromhex(game_id), next(iter(self.hub.games.values()))["game_id"])

    def test_konni_games_are_forwarded_and_normalised(self):
        # What the client cannot see by itself is forwarded from Konni; every
        # entry must carry the fields the client reads.
        self.hub.konni_games = [
            dict(started=True, spectatable=True, host_name="Foreign", client_name="Player",
                 ip="65.108.63.185:50033", host_character="yukari",
                 client_character="patchouli", host_country="cn", client_country="jp",
                 host_build="", verified=False, konni=True)]
        games = self.hub.list_games()
        forwarded = [game for game in games if game.get("konni")]
        self.assertEqual(1, len(forwarded))
        for field in ("started", "spectatable", "host_name", "client_name", "ip",
                      "host_character", "client_character", "host_country",
                      "client_country", "verified", "host_build"):
            self.assertIn(field, forwarded[0])
        self.assertEqual("yukari", forwarded[0]["host_character"])

    def test_konni_does_not_duplicate_a_match_we_already_report(self):
        self.publish(6002, 100, [dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                                      host_name="Host", client_name="Guest")])
        self.hub.konni_games = [
            dict(started=True, spectatable=True, host_name="Host", client_name="Guest",
                 ip="65.108.63.185:50033", host_character="reimu",
                 client_character="marisa", host_country="", client_country="",
                 host_build="", verified=False, konni=True),
            dict(started=True, spectatable=True, host_name="Other", client_name="Pair",
                 ip="65.108.63.185:50034", host_character="sakuya",
                 client_character="youmu", host_country="", client_country="",
                 host_build="", verified=False, konni=True)]
        pairs = [(game.get("host_name"), game.get("client_name"))
                 for game in self.hub.list_games()]
        self.assertEqual(1, pairs.count(("Host", "Guest")))
        self.assertIn(("Other", "Pair"), pairs)

    def test_konni_only_publishes_nothing_of_our_own(self):
        # --konni-only turns the relay into a plain forwarder for the public list:
        # our started matches and registered waiting hosts are not served, and no
        # relay port is bound for a match we are told about.
        control_port = free_udp_port()
        relay_port = free_udp_port()
        hub = hub_module.Hub("127.0.0.1", "43.136.23.115", 0, control_port,
                             relay_port, relay_port, allow_private_targets=True,
                             konni_only=True)
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.sendto(json.dumps(dict(lobby=6002, instance=100, games=[
                    dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                         host_name="Host", client_name="Guest")])).encode(),
                    ("127.0.0.1", control_port))
            hub.receive_control()
            self.assertEqual({}, hub.games)
            self.assertEqual([], hub.list_games())
            # A waiting host that registers with us is acknowledged but not listed.
            self.assertTrue(hub.add_host(dict(host="8.8.8.8", port=10800,
                                              profile_name="Host", message="Ready"),
                                         ("8.8.8.8", 40000)))
            self.assertEqual([], hub.list_games())
            hub.konni_games = [
                dict(started=True, spectatable=True, host_name="Foreign",
                     client_name="Player", ip="65.108.63.185:50033",
                     host_character="yukari", client_character="patchouli",
                     host_country="cn", client_country="jp", host_build="",
                     verified=False, konni=True)]
            games = hub.list_games()
            self.assertEqual(1, len(games))
            self.assertTrue(all(game.get("konni") for game in games))
            self.assertEqual("yukari", games[0]["host_character"])
        finally:
            for key in list(hub.games):
                hub.close_game(key)
            hub.selector.unregister(hub.control)
            hub.control.close()
            hub.selector.close()

    def test_konni_entries_are_sanitised(self):
        # Entries without a usable address, or with the wrong shape, are dropped
        # rather than handed to the client.
        self.hub.konni_games = []
        real_open = hub_module.urllib.request.urlopen

        class FakeResponse:
            def __init__(self, payload):
                self.payload = payload

            def read(self):
                return self.payload

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        hub_module.urllib.request.urlopen = lambda request, timeout=None: FakeResponse(
            json.dumps([{"started": True, "host_name": "A", "client_name": "B"},
                        {"started": True, "host_name": "C", "client_name": "D",
                         "ip": "1.2.3.4:5", "host_character": "reimu"},
                        "not-a-dict"]).encode())
        try:
            games = self.hub.fetch_konni()
        finally:
            hub_module.urllib.request.urlopen = real_open
        self.assertEqual(1, len(games))
        self.assertEqual(("C", "D"), (games[0]["host_name"], games[0]["client_name"]))
        self.assertEqual("reimu", games[0]["host_character"])
        self.assertEqual("", games[0]["client_character"])

    def test_hostlist_put_is_rate_limited(self):
        entry = dict(host="8.8.8.8", port=10800, profile_name="Host", message="Ready")
        self.assertTrue(self.hub.add_host(entry, "1.2.3.4"))
        self.assertFalse(self.hub.add_host(entry, "1.2.3.4"))
        self.assertEqual("Ready", self.hub.list_games()[0]["message"])

    def test_hello_embedded_relay_address_is_translated(self):
        relay = ("43.136.23.115", 20000)
        target = ("124.223.180.38", 51011)
        extra = bytes.fromhex("000040c00000a0c0")
        sockaddr = b"\x02\x00" + relay[1].to_bytes(2, "big") + \
            socket.inet_aton(relay[0]) + extra
        hello = b"\x01" + sockaddr + sockaddr + b"\x00\x00\x00\xbc"
        converted = hub_module.rewrite_hello_target(hello, relay, target)
        expected = b"\x02\x00" + target[1].to_bytes(2, "big") + \
            socket.inet_aton(target[0]) + extra
        self.assertEqual(b"\x01" + expected + expected + hello[-4:], converted)
        self.assertEqual(hello, hub_module.rewrite_hello_target(hello, ("1.2.3.4", 20000), target))

    def test_unverified_match_is_not_listed(self):
        game = dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                    host_name="Host", client_name="Guest")
        self.publish(6002, 100, [game])
        key = next(iter(self.hub.games))
        self.hub.games[key]["spectatable"] = False
        self.assertEqual([], self.hub.list_games())

    def test_probe_lets_go_of_the_slot_while_the_match_data_is_missing(self):
        # The handshake works but the match has not started (character select):
        # the probe must quit after PROBE_MATCH_WAIT instead of holding the
        # host's only spectator slot and pushing real clients out.
        host_port = free_udp_port()
        host = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host.bind(("127.0.0.1", host_port))
        host.settimeout(0.2)
        trace = []
        self.publish(6002, 100, [dict(machine=1, generation=1, host="127.0.0.1", port=host_port,
                                      host_name="Host", client_name="Guest")])
        stop = threading.Event()

        def pump():
            while not stop.is_set():
                for ready, _ in self.hub.selector.select(timeout=0.05):
                    kind, *details = ready.data
                    with self.hub.lock:
                        if kind == "listener":
                            self.hub.receive_viewer(details[0], details[1])
                        elif kind == "upstream":
                            self.hub.receive_upstream(details[0], details[1], details[2])

        def fake_host():
            while not stop.is_set():
                try:
                    data, address = host.recvfrom(4096)
                except socket.timeout:
                    continue
                if data[0] == 0x01:
                    host.sendto(b"\x03", address)
                elif data[0] == 0x05:
                    # accepts the handshake but never announces a match
                    host.sendto(bytes([0x06]) + bytes(80), address)

        threads = [threading.Thread(target=pump, daemon=True),
                   threading.Thread(target=fake_host, daemon=True)]
        for thread in threads:
            thread.start()
        saved = hub_module.PROBE_MATCH_WAIT
        hub_module.PROBE_MATCH_WAIT = 0.3
        started = time.monotonic()
        try:
            characters, reachable, incompatible = self.hub.probe_characters(
                self.relay_port, trace=trace)
        finally:
            elapsed = time.monotonic() - started
            hub_module.PROBE_MATCH_WAIT = saved
            stop.set()
            for thread in threads:
                thread.join(timeout=2)
            host.close()
        self.assertTrue(reachable)
        self.assertIsNone(characters)
        self.assertIn(hub_module.INIT_SUCCESS, trace)
        self.assertLess(elapsed, 2.0, "the probe held the spectator slot too long")

    def test_probe_skips_a_match_a_real_client_is_watching(self):
        self.publish(6002, 100, [dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                                      host_name="Host", client_name="Guest")])
        key = next(iter(self.hub.games))
        game = self.hub.games[key]
        now = game["probe_after"]
        self.assertEqual([(key, game["port"])], self.hub.probe_candidates(now))
        # A real client whose session is up is left to fill the characters ...
        game["probe_after"] = 0.0
        game["probe_attempts"] = 0
        game["viewers"][("203.0.113.9", 5000)] = dict(
            upstreams={}, last=time.monotonic(), actual_targets={}, pending_route=None,
            last_sent_route=game["port"], spectator_ready=True)
        self.assertEqual([], self.hub.probe_candidates(time.monotonic()))
        # ... but a client whose attempt is still failing must not block the
        # match's one probe.
        game["viewers"][("203.0.113.9", 5000)]["spectator_ready"] = False
        self.assertEqual([(key, game["port"])], self.hub.probe_candidates(time.monotonic()))
        game["probe_attempts"] = 0
        del game["viewers"][("203.0.113.9", 5000)]
        self.assertEqual([(key, game["port"])], self.hub.probe_candidates(time.monotonic()))

    def test_quit_immediately_releases_the_viewer_session(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as host, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as viewer:
            host.bind(("127.0.0.1", 0))
            host.settimeout(1)
            viewer.bind(("127.0.0.1", 0))
            self.publish(6002, 100, [dict(machine=1, generation=1,
                host="127.0.0.1", port=host.getsockname()[1],
                host_name="Host", client_name="Guest")])
            key = next(iter(self.hub.games))
            viewer.sendto(b"\x01" + bytes(36), ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            host.recvfrom(100)
            self.assertIn(viewer.getsockname(), self.hub.games[key]["viewers"])

            viewer.sendto(bytes([hub_module.QUIT]), ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            self.assertEqual(bytes([hub_module.QUIT]), host.recvfrom(100)[0])
            self.assertNotIn(viewer.getsockname(), self.hub.games[key]["viewers"])

    def test_ipv6_snapshot_uses_ipv6_only_without_ipv4(self):
        game = dict(machine=1, generation=1, host="not-an-ip", port=10800,
                    ipv6="2606:4700:4700::1111", port6=10801,
                    host_name="Host", client_name="Guest")
        self.publish(6002, 100, [game])
        target = next(iter(self.hub.games.values()))["target"]
        self.assertEqual(socket.AF_INET6, target[0])
        self.assertEqual("2606:4700:4700::1111", target[1])
        self.assertEqual(10801, target[2])
        self.assertEqual(("2606:4700:4700::1111", 10801, 0, 0), hub_module.target_sockaddr(target))

    def test_ipv6_root_can_redirect_to_ipv4_child(self):
        try:
            root = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
            root.bind(("::1", 0))
        except OSError:
            self.skipTest("IPv6 loopback unavailable")
        with root, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as child, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as viewer:
            child.bind(("127.0.0.1", 0))
            viewer.bind(("127.0.0.1", 0))
            root.settimeout(1)
            child.settimeout(1)
            viewer.settimeout(1)
            self.relay_port = free_udp_range(3)
            self.hub.ports = range(self.relay_port, self.relay_port + 3)
            self.publish(6002, 100, [dict(machine=1, generation=1,
                host="not-an-ip", port=11111, ipv6="::1", port6=root.getsockname()[1],
                host_name="Host", client_name="Guest")])
            key = next(iter(self.hub.games))
            self.assertEqual(socket.AF_INET6, self.hub.games[key]["target"][0])
            viewer.sendto(b"\x05" + bytes(64), ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            _, upstream_address = root.recvfrom(100)
            redirect = b"\x08" + (1).to_bytes(4, "little") + \
                hub_module.sockaddr(child.getsockname()) + bytes(48)
            root.sendto(redirect, upstream_address)
            self.hub.receive_upstream(key, viewer.getsockname(), socket.AF_INET6)
            rewritten, _ = viewer.recvfrom(100)
            child_port = hub_module.parse_sockaddr(rewritten[5:21])[1]
            viewer.sendto(b"\x05child", ("127.0.0.1", child_port))
            self.hub.receive_viewer(key, child_port)
            payload, child_upstream = child.recvfrom(100)
            self.assertEqual(b"\x05child", payload)
            child.sendto(b"\x06accepted", child_upstream)
            self.hub.receive_upstream(key, viewer.getsockname(), socket.AF_INET)
            self.assertEqual(b"\x06accepted", viewer.recvfrom(100)[0])

    def test_ipv4_is_preferred_when_both_endpoints_are_available(self):
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as root, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as fallback, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as viewer:
            try:
                root.bind(("::1", 0))
            except OSError:
                self.skipTest("IPv6 loopback unavailable")
            fallback.bind(("127.0.0.1", 0))
            viewer.bind(("127.0.0.1", 0))
            fallback.settimeout(1)
            self.publish(6002, 100, [dict(machine=1, generation=1,
                host="127.0.0.1", port=fallback.getsockname()[1],
                ipv6="::1", port6=root.getsockname()[1],
                host_name="Host", client_name="Guest")])
            key = next(iter(self.hub.games))
            request = b"\x05" + bytes(64)
            viewer.sendto(request, ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            self.assertEqual(request, fallback.recvfrom(100)[0])

    def test_ipv4_hello_is_sent_without_waiting_for_ipv6(self):
        try:
            root = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
            root.bind(("::1", 0))
        except OSError:
            self.skipTest("IPv6 loopback unavailable")
        with root, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as fallback, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as viewer:
            fallback.bind(("127.0.0.1", 0))
            viewer.bind(("127.0.0.1", 0))
            fallback.settimeout(1)
            self.publish(6002, 100, [dict(machine=1, generation=1,
                host="127.0.0.1", port=fallback.getsockname()[1],
                ipv6="::1", port6=root.getsockname()[1],
                host_name="Host", client_name="Guest")])
            key = next(iter(self.hub.games))
            relay = ("43.136.23.115", self.relay_port)
            hello = b"\x01" + hub_module.sockaddr(relay) * 2 + bytes.fromhex("000000bc")
            viewer.sendto(hello, ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            packet, upstream = fallback.recvfrom(100)
            self.assertEqual(fallback.getsockname(), hub_module.parse_sockaddr(packet[1:17]))
            self.assertEqual(fallback.getsockname(), hub_module.parse_sockaddr(packet[17:33]))
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reply:
                reply.bind(("127.0.0.1", 0))
                reply.sendto(b"\x03", upstream)
            self.hub.receive_upstream(key, viewer.getsockname(), socket.AF_INET)
            viewer.settimeout(1)
            self.assertEqual(b"\x03", viewer.recvfrom(100)[0])

    def test_delayed_ipv4_answer_is_still_relayed(self):
        # The announced IPv6 endpoint is only ever tried *next to* the match's
        # own node, so a slow IPv4 answer must still reach the viewer.
        try:
            endpoint = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
            endpoint.bind(("::1", 0))
        except OSError:
            self.skipTest("IPv6 loopback unavailable")
        with endpoint, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as root, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as viewer:
            root.bind(("127.0.0.1", 0))
            viewer.bind(("127.0.0.1", 0))
            root.settimeout(1)
            endpoint.settimeout(0.2)
            viewer.settimeout(1)
            self.publish(6002, 100, [dict(machine=1, generation=1,
                host="127.0.0.1", port=root.getsockname()[1],
                ipv6="::1", port6=endpoint.getsockname()[1],
                host_name="Host", client_name="Guest")])
            key = next(iter(self.hub.games))
            relay = ("43.136.23.115", self.relay_port)
            hello = b"\x01" + hub_module.sockaddr(relay) * 2 + bytes.fromhex("000000bc")
            viewer.sendto(hello, ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            _, upstream4 = root.recvfrom(100)
            state = self.hub.games[key]["viewers"][viewer.getsockname()]
            self.assertTrue(self.hub.use_fallback(key, viewer.getsockname(), state))
            self.assertEqual(hello[0], endpoint.recvfrom(100)[0][0])

            # the match's own node answers late; the answer still gets through
            root.sendto(b"\x03", upstream4)
            self.hub.receive_upstream(key, viewer.getsockname(), socket.AF_INET)
            self.assertEqual(b"\x03", viewer.recvfrom(100)[0])
            # ... and the session keeps using it
            request = b"\x05" + bytes(64)
            viewer.sendto(request, ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            self.assertEqual(request, root.recvfrom(100)[0])

    def test_redirect_also_knocks_on_the_client_node(self):
        # The protocol doc: the host's only child is the client, so a host always
        # redirects a spectator to the client and the first spectator slot is
        # there. The redirect may name a relay in front of it, so the address the
        # lobby reported for that player is knocked on as well.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as root, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client_node, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as viewer:
            root.bind(("127.0.0.1", 0))
            client_node.bind(("127.0.0.1", hub_module.CLIENT_GAME_PORT))
            viewer.bind(("127.0.0.1", 0))
            root.settimeout(1)
            client_node.settimeout(1)
            viewer.settimeout(1)
            # reserve the relay ports only after every test socket is bound, so
            # no ephemeral port can be stolen from the range
            self.relay_port = free_udp_range(3)
            self.hub.ports = range(self.relay_port, self.relay_port + 3)
            self.publish(6002, 100, [dict(machine=1, generation=1,
                host="127.0.0.1", port=root.getsockname()[1],
                client_ip="127.0.0.1", host_name="Host", client_name="Guest")])
            key = next(iter(self.hub.games))
            relay = ("43.136.23.115", self.relay_port)
            hello = b"\x01" + hub_module.sockaddr(relay) * 2 + bytes.fromhex("000000bc")
            viewer.sendto(hello, ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            root.recvfrom(100)
            request = b"\x05" + bytes(64)
            viewer.sendto(request, ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            _, upstream = root.recvfrom(100)
            # the redirect names a different node, so the client node is greeted
            redirect = b"\x08" + (1).to_bytes(4, "little") + \
                hub_module.sockaddr(("127.0.0.1", 6)) + bytes(48)
            root.sendto(redirect, upstream)
            self.hub.receive_upstream(key, viewer.getsockname(), socket.AF_INET)
            greeted, _ = client_node.recvfrom(200)
            self.assertEqual(0x01, greeted[0])
            self.assertEqual(37, len(greeted))
            asked, _ = client_node.recvfrom(200)
            self.assertEqual(0x05, asked[0])
            # the redirected path is still the primary one
            forwarded, _ = viewer.recvfrom(100)
            self.assertEqual(8, forwarded[0])

    def test_client_node_is_not_knocked_twice(self):
        game = dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                    client_ip="127.0.0.1", host_name="Host", client_name="Guest")
        self.publish(6002, 100, [game])
        key = next(iter(self.hub.games))
        self.relay_port = free_udp_range(3)
        self.hub.ports = range(self.relay_port, self.relay_port + 3)
        state = dict(upstreams={}, last_hello=b"\x01" + bytes(36), last_init=b"\x05" + bytes(64))
        self.assertTrue(self.hub.knock_client_node(key, ("1.2.3.4", 5), state, None))
        self.assertFalse(self.hub.knock_client_node(key, ("1.2.3.4", 5), state, None))
        # a redirect that already names the client node adds nothing
        state2 = dict(last_hello=b"\x01" + bytes(36), last_init=None)
        self.assertFalse(self.hub.knock_client_node(key, ("1.2.3.4", 5), state2,
                                                    ("127.0.0.1", hub_module.CLIENT_GAME_PORT)))

    def test_redirect_is_passed_through_without_diverting_to_ipv6(self):
        # Regression: a REDIRECT means the node in front of the match has no
        # free spectator slot. That redirect is the path a real client follows
        # through the public forwarding services, so the relay must forward it
        # and keep the session on the same target - it must not silently move
        # the viewer to the lobby's announced IPv6 endpoint instead.
        try:
            endpoint = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
            endpoint.bind(("::1", 0))
        except OSError:
            self.skipTest("IPv6 loopback unavailable")
        with endpoint, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as root, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as viewer:
            root.bind(("127.0.0.1", 0))
            viewer.bind(("127.0.0.1", 0))
            root.settimeout(1)
            endpoint.settimeout(0.2)
            viewer.settimeout(1)
            self.publish(6002, 100, [dict(machine=1, generation=1,
                host="127.0.0.1", port=root.getsockname()[1],
                ipv6="::1", port6=endpoint.getsockname()[1],
                host_name="Host", client_name="Guest")])
            key = next(iter(self.hub.games))
            relay = ("43.136.23.115", self.relay_port)
            hello = b"\x01" + hub_module.sockaddr(relay) * 2 + bytes.fromhex("000000bc")
            viewer.sendto(hello, ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            root.recvfrom(100)
            viewer.sendto(b"\x05" + bytes(64), ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            _, upstream = root.recvfrom(100)
            redirect = b"\x08" + (1).to_bytes(4, "little") + \
                hub_module.sockaddr(("127.0.0.1", 6)) + bytes(48)
            root.sendto(redirect, upstream)
            self.hub.receive_upstream(key, viewer.getsockname(), socket.AF_INET)
            # the viewer gets the redirect ...
            forwarded, _ = viewer.recvfrom(100)
            self.assertEqual(8, forwarded[0])
            self.assertEqual(69, len(forwarded))
            # ... the session keeps talking to the same node ...
            viewer.sendto(b"\x05" + bytes(64), ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            self.assertEqual(b"\x05" + bytes(64), root.recvfrom(100)[0])
            # ... and the IPv6 endpoint is never contacted on this path
            with self.assertRaises(socket.timeout):
                endpoint.recvfrom(100)


    def test_ipv6map_announcement_moves_the_session_to_the_named_endpoint(self):
        try:
            announced = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
            announced.bind(("::1", 0))
        except OSError:
            self.skipTest("IPv6 loopback unavailable")
        with announced, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as base, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as viewer:
            base.bind(("127.0.0.1", 0))
            viewer.bind(("127.0.0.1", 0))
            base.settimeout(1)
            announced.settimeout(1)
            viewer.settimeout(1)
            self.publish(6002, 100, [dict(machine=1, generation=1,
                host="127.0.0.1", port=base.getsockname()[1],
                host_name="Host", client_name="Guest")])
            key = next(iter(self.hub.games))
            hello = b"\x01" + hub_module.sockaddr(("43.136.23.115", self.relay_port)) * 2 + \
                bytes.fromhex("000000bc")
            viewer.sendto(hello, ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            base.recvfrom(100)
            request = b"\x05" + bytes(64)
            viewer.sendto(request, ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            _, upstream = base.recvfrom(100)
            announcement = bytes([hub_module.IPV6MAP_ANNOUNCE, hub_module.IPV6MAP_ANNOUNCE_HOP]) + \
                bytes(4) + socket.inet_pton(socket.AF_INET6, "::1") + \
                announced.getsockname()[1].to_bytes(2, "big") + bytes(48)
            base.sendto(announcement, upstream)
            self.hub.receive_upstream(key, viewer.getsockname(), socket.AF_INET)
            # The announcement is consumed by the relay and the handshake is
            # replayed against the announced endpoint.
            payload, announced_upstream = announced.recvfrom(200)
            self.assertEqual(hello, payload)
            self.assertEqual(request, announced.recvfrom(200)[0])
            announced.sendto(b"\x06accepted", announced_upstream)
            self.hub.receive_upstream(key, viewer.getsockname(), socket.AF_INET6)
            self.assertEqual(b"\x06accepted", viewer.recvfrom(100)[0])
            # Subsequent viewer traffic follows the switched endpoint as well.
            viewer.sendto(b"\x0e\x0bpayload", ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            self.assertEqual(b"\x0e\x0bpayload", announced.recvfrom(100)[0])

    def test_ipv6map_announcement_is_ignored_after_the_hop_limit(self):
        game = dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                    host_name="Host", client_name="Guest")
        self.publish(6002, 100, [game])
        key = next(iter(self.hub.games))
        announcement = bytes([hub_module.IPV6MAP_ANNOUNCE, hub_module.IPV6MAP_ANNOUNCE_HOP]) + \
            bytes(4) + socket.inet_pton(socket.AF_INET6, "2606:4700:4700::1111") + \
            (10801).to_bytes(2, "big") + bytes(48)
        self.assertEqual(("2606:4700:4700::1111", 10801), hub_module.ipv6map_endpoint(announcement))
        self.assertIsNone(hub_module.ipv6map_endpoint(announcement[:20]))
        self.assertIsNone(hub_module.ipv6map_endpoint(b"\x01" + announcement[1:]))
        self.assertIsNone(hub_module.ipv6map_endpoint(b"\x36\x04" + bytes(40)))

    def test_game_match_characters_are_parsed(self):
        def player(character, skin, deck_id, deck_size):
            return bytes([character, skin, deck_id, deck_size]) + bytes(deck_size * 2) + b"\x00"

        packet = bytes([hub_module.HOST_GAME, hub_module.GAME_MATCH]) + \
            player(9, 2, 23, 20) + player(5, 1, 30, 20) + bytes([17, 16, 1, 2, 3, 4, 48])
        self.assertEqual(("suika", "youmu"), hub_module.parse_game_match(packet))
        self.assertIsNone(hub_module.parse_game_match(packet[:8]))
        self.assertIsNone(hub_module.parse_game_match(b"\x0d\x09" + packet[2:]))
        self.assertIsNone(hub_module.parse_game_match(bytes([hub_module.HOST_GAME, hub_module.GAME_MATCH]) +
                                                      player(200, 0, 1, 0) + player(0, 0, 1, 0) + bytes(7)))

    def test_modded_match_is_reported_incompatible(self):
        # Real capture from a host running a character mod: both character ids
        # are far outside the vanilla range, and the vanilla characters cannot
        # be read out of it.
        modded = bytes.fromhex("0d04840000007a8d0000007c830095000000af")
        self.assertEqual(([132, 141], 131), hub_module.parse_match_ids(modded))
        self.assertIn("132", hub_module.incompatible_match_reason(hub_module.parse_match_ids(modded)))
        self.assertIsNone(hub_module.parse_game_match(modded))
        # Real capture from a normal match.
        vanilla = bytes.fromhex(
            "0d041000051405000500050005000a000a000c000c000c000e0069006900690069006a006a006a006a"
            "00cc00d000001005051400000d0064006400640064006900690069006900ce00ce00cf00cf00d000"
            "d000d500d500d500d500010d0df4078dab01")
        self.assertEqual(([16, 16], 13), hub_module.parse_match_ids(vanilla))
        self.assertEqual("", hub_module.incompatible_match_reason(
            hub_module.parse_match_ids(vanilla)))
        self.assertEqual(("cirno", "cirno"), hub_module.parse_game_match(vanilla))
        # Vanilla stage ids reach 38 (SokuLib Stage.hpp), so a high stage alone
        # must not mark a match as modded.
        self.assertEqual("", hub_module.incompatible_match_reason(([5, 9], 33)))
        # The character select placeholder has no decks but valid ids.
        placeholder = bytes([hub_module.HOST_GAME, hub_module.GAME_MATCH]) + \
            bytes([0, 0, 1, 0, 0]) + bytes([3, 0, 1, 0, 0]) + bytes([3, 4, 1, 2, 3, 4, 5])
        self.assertEqual(([0, 3], 3), hub_module.parse_match_ids(placeholder))
        self.assertEqual("", hub_module.incompatible_match_reason(
            hub_module.parse_match_ids(placeholder)))
        self.assertEqual("", hub_module.incompatible_match_reason(None))

    def test_incompatible_games_stay_hidden(self):
        self.publish(6002, 100, [dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                                      host_name="Mod", client_name="Guest")])
        key = next(iter(self.hub.games))
        self.assertEqual(1, len(self.hub.list_games()))
        self.hub.record_probe_result(key, None, False, "Soku2 version 2.4a")
        self.assertEqual([], self.hub.list_games())
        self.assertEqual("Soku2 version 2.4a", self.hub.games[key]["incompatible"])
        # A later successful handshake must not bring the match back ...
        self.hub.record_probe_result(key, ("reimu", "marisa"), True)
        self.assertEqual([], self.hub.list_games())
        self.assertFalse(self.hub.games[key]["spectatable"])
        # ... and it is not probed again either.
        now = time.monotonic() + 10 ** 6
        self.assertEqual([], self.hub.probe_candidates(now))

    def test_probe_reports_soku2_hosts_through_the_relay(self):
        host_port = free_udp_port()
        host = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host.bind(("127.0.0.1", host_port))
        host.settimeout(0.2)
        self.publish(6002, 100, [dict(machine=1, generation=1, host="127.0.0.1", port=host_port,
                                      host_name="Mod", client_name="Guest")])
        stop = threading.Event()

        def pump():
            while not stop.is_set():
                for ready, _ in self.hub.selector.select(timeout=0.05):
                    kind, *details = ready.data
                    with self.hub.lock:
                        if kind == "listener":
                            self.hub.receive_viewer(details[0], details[1])
                        elif kind == "upstream":
                            self.hub.receive_upstream(details[0], details[1], details[2])

        def fake_host():
            while not stop.is_set():
                try:
                    data, address = host.recvfrom(4096)
                except socket.timeout:
                    continue
                if data[0] == 0x01:
                    host.sendto(b"\x03", address)
                elif data[0] == 0x05:
                    host.sendto(bytes([0x06]) + bytes(80), address)
                elif data[0] == hub_module.SOKU2_VERSION_REQUEST:
                    host.sendto(bytes([hub_module.SOKU2_VERSION_REQUEST, 2, 4, ord("a")]), address)

        threads = [threading.Thread(target=pump, daemon=True),
                   threading.Thread(target=fake_host, daemon=True)]
        for thread in threads:
            thread.start()
        try:
            trace = []
            characters, reachable, incompatible = self.hub.probe_characters(
                self.relay_port, trace=trace)
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=2)
            host.close()
        self.assertTrue(reachable)
        self.assertIsNone(characters)
        self.assertEqual("Soku2 version 2.4a", incompatible)
        # the trace records what the session saw, for diagnosing quiet matches
        self.assertIn(0x03, trace)                              # OLLEH
        self.assertIn(hub_module.INIT_SUCCESS, trace)
        self.assertIn(hub_module.SOKU2_VERSION_REQUEST, trace)

    def test_probe_never_guesses_a_marker_outside_the_table(self):
        # Only the known netcode-mod markers are probed. A host demanding
        # anything else (an unknown mod) is left alone: no marker is guessed
        # for, so the probe stays as quiet as it is for an unreachable match.
        accepted = bytes([0xFF]) + hub_module.NOROLL_ID_SUFFIX
        for hint in range(hub_module.MAX_HINT_GAME_IDS):
            self.hub.learn_game_id(bytes([hint]) + bytes.fromhex("aabbccddeeff00112233445566778899"))
        host_port = free_udp_port()
        host = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host.bind(("127.0.0.1", host_port))
        host.settimeout(0.2)
        seen = []
        self.publish(6002, 100, [dict(machine=1, generation=1, host="127.0.0.1", port=host_port,
                                      host_name="Host", client_name="Guest")])
        stop = threading.Event()

        def pump():
            while not stop.is_set():
                for ready, _ in self.hub.selector.select(timeout=0.05):
                    kind, *details = ready.data
                    with self.hub.lock:
                        if kind == "listener":
                            self.hub.receive_viewer(details[0], details[1])
                        elif kind == "upstream":
                            self.hub.receive_upstream(details[0], details[1], details[2])

        def fake_host():
            while not stop.is_set():
                try:
                    data, address = host.recvfrom(4096)
                except socket.timeout:
                    continue
                if data[0] == 0x01:
                    host.sendto(b"\x03", address)
                elif data[0] == 0x05:
                    seen.append(data[1:17])
                    if data[1:17] == accepted:
                        player = bytes([16, 0, 5, 20]) + bytes(40) + bytes([0])
                        match = bytes([hub_module.HOST_GAME, hub_module.GAME_MATCH]) + \
                            player + player + bytes([13, 13, 1, 2, 3, 4, 1])
                        host.sendto(bytes([0x06]) + bytes(80), address)
                        host.sendto(match, address)

        threads = [threading.Thread(target=pump, daemon=True),
                   threading.Thread(target=fake_host, daemon=True)]
        for thread in threads:
            thread.start()
        try:
            characters, reachable, incompatible = self.hub.probe_characters(self.relay_port)
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=2)
            host.close()
        self.assertEqual(hub_module.SPECTATE_GAME_IDS[0], seen[0])
        self.assertNotIn(accepted, seen)
        self.assertLessEqual(len(set(seen)),
                             len(hub_module.SPECTATE_GAME_IDS) + hub_module.MAX_HINT_GAME_IDS)
        self.assertFalse(reachable)
        self.assertIsNone(characters)
        self.assertEqual("", incompatible)

    def test_probe_only_limits_probing_to_named_players(self):
        self.hub.probe_only = ["柍晽"]
        self.relay_port = free_udp_range(3)
        self.hub.ports = range(self.relay_port, self.relay_port + 3)
        self.publish(6002, 100, [
            dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                 host_name="柍晽", client_name="Other"),
            dict(machine=2, generation=1, host="8.8.8.9", port=10800,
                 host_name="Someone", client_name="Else")])
        due = max(game["probe_after"] for game in self.hub.games.values())
        candidates = self.hub.probe_candidates(due)
        self.assertEqual(1, len(candidates))
        self.assertEqual("柍晽", self.hub.games[candidates[0][0]]["host_name"])
        # the filtered match keeps waiting instead of spending its one probe
        other = next(key for key, game in self.hub.games.items()
                     if game["host_name"] == "Someone")
        self.assertEqual(0, self.hub.games[other]["probe_attempts"])
        # clearing the filter lets it be probed as usual
        self.hub.probe_only = []
        self.assertIn(other, [key for key, _ in self.hub.probe_candidates(due)])

    def test_probe_is_quiet_with_a_silent_host(self):
        # A host that greets us but never answers an INIT_REQUEST must not be
        # spammed: two INIT_REQUESTs per known game id, no more.
        host_port = free_udp_port()
        host = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host.bind(("127.0.0.1", host_port))
        host.settimeout(0.2)
        seen = []
        hellos = []
        self.publish(6002, 100, [dict(machine=1, generation=1, host="127.0.0.1", port=host_port,
                                      host_name="Host", client_name="Guest")])
        stop = threading.Event()

        def pump():
            while not stop.is_set():
                for ready, _ in self.hub.selector.select(timeout=0.05):
                    kind, *details = ready.data
                    with self.hub.lock:
                        if kind == "listener":
                            self.hub.receive_viewer(details[0], details[1])
                        elif kind == "upstream":
                            self.hub.receive_upstream(details[0], details[1], details[2])

        def fake_host():
            while not stop.is_set():
                try:
                    data, address = host.recvfrom(4096)
                except socket.timeout:
                    continue
                if data[0] == 0x01:
                    hellos.append(1)
                    host.sendto(b"\x03", address)
                elif data[0] == 0x05:
                    seen.append(data[1:17])

        threads = [threading.Thread(target=pump, daemon=True),
                   threading.Thread(target=fake_host, daemon=True)]
        for thread in threads:
            thread.start()
        try:
            characters, reachable, incompatible = self.hub.probe_characters(self.relay_port)
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=2)
            host.close()
        self.assertFalse(reachable)
        self.assertIsNone(characters)
        counts = {}
        for game_id in seen:
            counts[game_id] = counts.get(game_id, 0) + 1
        self.assertLessEqual(len(counts), hub_module.MAX_MARKER_CANDIDATES)
        self.assertTrue(all(count <= 2 for count in counts.values()), counts)
        # the first greeting is the game's burst of five, then one per retry
        self.assertLessEqual(len(hellos), hub_module.HELLO_BURST + 1)

    def test_probe_keeps_the_game_id_once_the_host_answered(self):
        # After a REDIRECT the host owns the session: rotating to another id
        # would look like a different spectator joining, so the accepted id has
        # to be kept.
        host_port = free_udp_port()
        host = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host.bind(("127.0.0.1", host_port))
        host.settimeout(0.2)
        after_redirect = []
        self.publish(6002, 100, [dict(machine=1, generation=1, host="127.0.0.1", port=host_port,
                                      host_name="Host", client_name="Guest")])
        stop = threading.Event()

        def pump():
            while not stop.is_set():
                for ready, _ in self.hub.selector.select(timeout=0.05):
                    kind, *details = ready.data
                    with self.hub.lock:
                        if kind == "listener":
                            self.hub.receive_viewer(details[0], details[1])
                        elif kind == "upstream":
                            self.hub.receive_upstream(details[0], details[1], details[2])

        def fake_host():
            redirected = False
            while not stop.is_set():
                try:
                    data, address = host.recvfrom(4096)
                except socket.timeout:
                    continue
                if data[0] == 0x01:
                    host.sendto(b"\x03", address)
                elif data[0] == 0x05:
                    if not redirected:
                        redirected = True
                        redirect = bytes([hub_module.REDIRECT]) + (1).to_bytes(4, "little") + \
                            hub_module.sockaddr(("127.0.0.1", host_port)) + bytes(48)
                        host.sendto(redirect, address)
                        continue
                    after_redirect.append(data[1:17])
                    if data[1:17] == hub_module.SPECTATE_GAME_IDS[0]:
                        player = bytes([16, 0, 5, 20]) + bytes(40) + bytes([0])
                        match = bytes([hub_module.HOST_GAME, hub_module.GAME_MATCH]) + \
                            player + player + bytes([13, 13, 1, 2, 3, 4, 1])
                        host.sendto(bytes([0x06]) + bytes(80), address)
                        host.sendto(match, address)

        threads = [threading.Thread(target=pump, daemon=True),
                   threading.Thread(target=fake_host, daemon=True)]
        for thread in threads:
            thread.start()
        try:
            characters, reachable, incompatible = self.hub.probe_characters(self.relay_port)
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=2)
            host.close()
        self.assertTrue(reachable)
        self.assertEqual(("cirno", "cirno"), characters)
        self.assertTrue(after_redirect)
        self.assertEqual({hub_module.SPECTATE_GAME_IDS[0]}, set(after_redirect))

    def test_probe_fetches_characters_through_the_ipv6_fallback(self):
        # A match whose IPv4 node stays completely silent often answers on the
        # IPv6 endpoint the lobby announced for it. The relay tries that endpoint
        # next to the silent one, so the probe can still learn the characters.
        try:
            endpoint = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
            endpoint.bind(("::1", 0))
        except OSError:
            self.skipTest("IPv6 loopback unavailable")
        host_port = free_udp_port()
        host = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host.bind(("127.0.0.1", host_port))
        host.settimeout(0.2)
        endpoint.settimeout(0.2)
        dead_port = free_udp_port()
        match = bytes([hub_module.HOST_GAME, hub_module.GAME_MATCH]) + \
            bytes([9, 2, 23, 20]) + bytes(40) + b"\x00" + \
            bytes([5, 1, 30, 20]) + bytes(40) + b"\x00" + \
            bytes([17, 16, 1, 2, 3, 4, 48])
        self.publish(6002, 100, [dict(machine=1, generation=1, host="127.0.0.1", port=host_port,
                                      ipv6="::1", port6=endpoint.getsockname()[1],
                                      host_name="Host", client_name="Guest")])
        stop = threading.Event()

        def pump():
            # mirrors the hub's own loop, including its periodic cleanup, which
            # is what starts the extra IPv6 attempt for a silent node
            while not stop.is_set():
                for ready, _ in self.hub.selector.select(timeout=0.05):
                    kind, *details = ready.data
                    with self.hub.lock:
                        if kind == "listener":
                            self.hub.receive_viewer(details[0], details[1])
                        elif kind == "upstream":
                            self.hub.receive_upstream(details[0], details[1], details[2])
                with self.hub.lock:
                    self.hub.cleanup(time.monotonic())

        def fake_ipv4_node():
            # Never answers: the relay falls back to the announced IPv6 endpoint
            while not stop.is_set():
                try:
                    host.recvfrom(4096)
                except socket.timeout:
                    continue

        def fake_ipv6_endpoint():
            while not stop.is_set():
                try:
                    data, address = endpoint.recvfrom(4096)
                except socket.timeout:
                    continue
                if data[0] == 0x01:
                    endpoint.sendto(b"\x03", address)
                elif data[0] == 0x05:
                    endpoint.sendto(bytes([0x06]) + bytes(80), address)
                    endpoint.sendto(match, address)

        threads = [threading.Thread(target=pump, daemon=True),
                   threading.Thread(target=fake_ipv4_node, daemon=True),
                   threading.Thread(target=fake_ipv6_endpoint, daemon=True)]
        for thread in threads:
            thread.start()
        try:
            characters, reachable, incompatible = self.hub.probe_characters(self.relay_port)
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=2)
            host.close()
            endpoint.close()
        self.assertEqual("", incompatible)
        self.assertTrue(reachable)
        self.assertEqual(("suika", "youmu"), characters)

    def test_probe_punch_request_opens_the_redirect_target(self):
        # protocol_123.md: after a REDIRECT the spectator asks the peer that
        # redirected it to punch the target - a HELLO whose peer_address is that
        # peer and whose target_address is the redirect target. The peer then
        # sends the target a PUNCH carrying the spectator, and the target answers
        # OLLEH, which is what opens its NAT for the spectator's INIT_REQUEST.
        host_port = free_udp_port()
        child_port = free_udp_port()
        host = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        child = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host.bind(("127.0.0.1", host_port))
        child.bind(("127.0.0.1", child_port))
        host.settimeout(0.2)
        child.settimeout(0.2)
        punch_requests = []
        child_requests = []
        self.relay_port = free_udp_range(4)
        self.hub.ports = range(self.relay_port, self.relay_port + 4)
        self.publish(6002, 100, [dict(machine=1, generation=1, host="127.0.0.1",
                                      port=host_port, host_name="Host", client_name="Guest")])
        stop = threading.Event()

        def pump():
            while not stop.is_set():
                for ready, _ in self.hub.selector.select(timeout=0.05):
                    kind, *details = ready.data
                    with self.hub.lock:
                        if kind == "listener":
                            self.hub.receive_viewer(details[0], details[1])
                        elif kind == "upstream":
                            self.hub.receive_upstream(details[0], details[1], details[2])

        def fake_host():
            while not stop.is_set():
                try:
                    data, address = host.recvfrom(4096)
                except socket.timeout:
                    continue
                if data[0] == 0x01:
                    peer = hub_module.parse_sockaddr(data[1:17])
                    target = hub_module.parse_sockaddr(data[17:33])
                    if target == child.getsockname():
                        punch_requests.append((peer, target))
                    host.sendto(b"\x03", address)
                elif data[0] == 0x05:
                    host.sendto(bytes([hub_module.REDIRECT]) + (1).to_bytes(4, "little") +
                                hub_module.sockaddr(child.getsockname()) + bytes(48), address)

        def fake_child():
            while not stop.is_set():
                try:
                    data, address = child.recvfrom(4096)
                except socket.timeout:
                    continue
                if data[0] == 0x01:
                    # what the peer's PUNCH makes the target do: greet us back
                    child.sendto(b"\x03", address)
                elif data[0] == 0x05:
                    child_requests.append(data)
                    first = bytes([9, 0, 5, 20]) + bytes(40) + bytes([0])
                    second = bytes([5, 1, 30, 20]) + bytes(40) + bytes([0])
                    match = bytes([hub_module.HOST_GAME, hub_module.GAME_MATCH]) + \
                        first + second + bytes([17, 16, 1, 2, 3, 4, 48])
                    child.sendto(bytes([0x06]) + bytes(80), address)
                    child.sendto(match, address)

        threads = [threading.Thread(target=pump, daemon=True),
                   threading.Thread(target=fake_host, daemon=True),
                   threading.Thread(target=fake_child, daemon=True)]
        for thread in threads:
            thread.start()
        try:
            characters, reachable, incompatible = self.hub.probe_characters(self.relay_port)
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=2)
            host.close()
            child.close()
        # the peer was asked to punch the target, naming itself and that target
        self.assertTrue(punch_requests, "no punch request HELLO reached the peer")
        self.assertEqual(("127.0.0.1", host_port), punch_requests[0][0])
        self.assertEqual(("127.0.0.1", child_port), punch_requests[0][1])
        # ... and the target, once it greeted us back, accepted the INIT_REQUEST
        self.assertTrue(child_requests)
        self.assertTrue(reachable)
        self.assertEqual(("suika", "youmu"), characters)

    def test_probe_gives_up_on_a_dead_redirect_target(self):
        # The client itself gives up on a match that redirects it into a tree
        # it cannot reach, so the probe must not spend its whole window on such
        # a child either; the match is simply reported as unverified and
        # retried later.
        host_port = free_udp_port()
        host = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host.bind(("127.0.0.1", host_port))
        host.settimeout(0.2)
        dead_port = free_udp_port()
        self.publish(6002, 100, [dict(machine=1, generation=1, host="127.0.0.1", port=host_port,
                                      host_name="Host", client_name="Guest")])
        stop = threading.Event()

        def pump():
            while not stop.is_set():
                for ready, _ in self.hub.selector.select(timeout=0.05):
                    kind, *details = ready.data
                    with self.hub.lock:
                        if kind == "listener":
                            self.hub.receive_viewer(details[0], details[1])
                        elif kind == "upstream":
                            self.hub.receive_upstream(details[0], details[1], details[2])

        def fake_host():
            while not stop.is_set():
                try:
                    data, address = host.recvfrom(4096)
                except socket.timeout:
                    continue
                if data[0] == 0x01:
                    host.sendto(b"\x03", address)
                elif data[0] == 0x05:
                    redirect = bytes([hub_module.REDIRECT]) + (1).to_bytes(4, "little") + \
                        hub_module.sockaddr(("127.0.0.1", dead_port)) + bytes(48)
                    host.sendto(redirect, address)

        threads = [threading.Thread(target=pump, daemon=True),
                   threading.Thread(target=fake_host, daemon=True)]
        for thread in threads:
            thread.start()
        started = time.monotonic()
        try:
            characters, reachable, incompatible = self.hub.probe_characters(self.relay_port)
        finally:
            elapsed = time.monotonic() - started
            stop.set()
            for thread in threads:
                thread.join(timeout=2)
            host.close()
        self.assertFalse(reachable)
        self.assertIsNone(characters)
        self.assertLess(elapsed, hub_module.PROBE_WAIT + hub_module.REDIRECT_WAIT + 2.0)

    def test_spectate_packets_match_the_client_format(self):
        relay = ("43.136.23.115", 5501)
        hello = hub_module.build_spectate_hello(relay)
        self.assertEqual(37, len(hello))
        self.assertEqual(0x01, hello[0])
        self.assertEqual(relay, hub_module.parse_sockaddr(hello[1:17]))
        self.assertEqual(relay, hub_module.parse_sockaddr(hello[17:33]))
        request = hub_module.build_init_request(hub_module.SPECTATE_GAME_IDS[0])
        self.assertEqual(65, len(request))
        self.assertEqual(0x05, request[0])
        self.assertEqual(hub_module.SPECTATE_GAME_IDS[0], request[1:17])
        replay = hub_module.build_replay_request(4, 2)
        self.assertEqual(bytes([0x0E, 0x0B, 4, 0, 0, 0, 2]), replay)

    def test_region_database_result_maps_to_a_flag_key(self):
        self.assertEqual("cn", hub_module.parse_geo_country("120.229.26.50 [中国–广东–深圳 移动]"))
        self.assertEqual("hk", hub_module.parse_geo_country("203.198.0.1 [中国–香港 电讯盈科]"))
        self.assertEqual("tw", hub_module.parse_geo_country("168.95.1.1 [中国–台湾 中华电信]"))
        self.assertEqual("mo", hub_module.parse_geo_country("202.175.3.8 [中国–澳门 澳门电讯]"))
        self.assertEqual("jp", hub_module.parse_geo_country("133.242.10.1 [日本 CZ88.NET]"))
        self.assertEqual("us", hub_module.parse_geo_country("8.8.8.8 [美国–加利福尼亚州–圣克拉拉 谷歌]"))
        self.assertEqual("gb", hub_module.parse_geo_country("212.58.244.1 [英国–英格兰 伯克郡 BBC]"))
        self.assertEqual("", hub_module.parse_geo_country("no brackets here"))
        self.assertEqual("", hub_module.parse_geo_country("1.2.3.4 [未知地区]"))

    def test_hub_keeps_host_and_client_region_fields(self):
        self.publish(6002, 100, [dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                                      host_ip="120.229.26.50", client_ip="133.242.10.1",
                                      host_name="Host", client_name="Guest")])
        game = next(iter(self.hub.games.values()))
        self.assertEqual("120.229.26.50", game["host_ip"])
        self.assertEqual("133.242.10.1", game["client_ip"])
        # unknown addresses stay empty rather than raising
        self.assertEqual("", self.hub.resolve_country("not-an-ip"))
        self.assertEqual("", self.hub.resolve_country("127.0.0.1"))

    def test_lobby_log_lines_map_names_to_countries(self):
        hub = self.hub
        hub.consume_region_chunk(
            "2026-09-19 01:34:04,柍晽 120.229.26.50 [中国 广东 深圳 移动] (4eb8a627) <a8b6dc2d> has joined the lobby.\n"
            "2026-09-19 00:59:26,渣网小菜逼 219.104.161.228 [日本 东京都 CZ88.NET] (00000000) <0> has joined the lobby.\n"
            "8.134.214.80_45388 223.73.177.125 [中国 广东 深圳 阿里云] (8d65625f) <42a80a58> has joined the lobby.\n"
            "2026-09-19 02:03:42,Azuki_chan has disconnected\n"
            "2026-09-19 02:10:00,Azuki_chan 171.222.182.23 [中国 四川")
        self.assertEqual("cn", hub.player_countries["柍晽"])
        self.assertEqual("jp", hub.player_countries["渣网小菜逼"])
        self.assertEqual("cn", hub.player_countries["8.134.214.80_45388"])
        self.assertEqual("223.73.177.125", hub.player_ips["8.134.214.80_45388"])
        self.assertNotIn("Azuki_chan", hub.player_countries)
        # the trailing partial line is kept for the next chunk
        self.assertTrue(hub.region_pending.startswith("2026-09-19 02:10:00"))
        hub.consume_region_chunk(" 电信] (9a304af4) <638d09a1> has joined the lobby.\n")
        self.assertEqual("cn", hub.player_countries["Azuki_chan"])
        self.assertEqual("", hub.region_pending)

    def test_lobby_log_country_overrides_the_game_address_fallback(self):
        self.publish(6002, 100, [dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                                      host_name="A", client_name="B")])
        key = next(iter(self.hub.games))
        self.hub.games[key]["host_country"] = "us"      # e.g. resolved from a relay
        self.hub.consume_region_line(
            "2026-09-19 02:03:38,A 133.242.10.1 [日本 东京都 CZ88.NET] (x) <y> has joined the lobby.")
        self.hub.games[key]["host_country"] = self.hub.player_countries["A"]
        self.assertEqual("jp", self.hub.games[key]["host_country"])

    def test_untimestamped_join_with_audit_commas(self):
        self.hub.consume_region_line(
            "A 133.242.10.1 (x) <y> [known-key,device=0123456789abcdef,proxy-no-hints] has joined the lobby.")
        self.assertEqual("133.242.10.1", self.hub.player_ips["A"])
        self.assertNotIn("A", self.hub.player_countries)

    def test_each_match_is_probed_exactly_once(self):
        self.publish(6002, 100, [dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                                      host_name="A", client_name="B")])
        key = next(iter(self.hub.games))
        game = self.hub.games[key]
        # due only after its staggered start
        self.assertEqual([], self.hub.probe_candidates(game["probe_after"] - 0.01))
        self.assertEqual([(key, game["port"])], self.hub.probe_candidates(game["probe_after"]))
        # the single attempt is spent: no outcome brings the match back
        self.assertEqual([], self.hub.probe_candidates(game["probe_after"] + 1))
        self.hub.record_probe_result(key, None, False)
        self.assertEqual([], self.hub.probe_candidates(time.monotonic() + 10 ** 6))
        # characters read once are never refreshed either
        game["probe_attempts"] = 0
        self.hub.record_probe_result(key, ("reimu", "marisa"), True)
        self.assertTrue(game["probe_done"])
        self.assertEqual([], self.hub.probe_candidates(time.monotonic() + 10 ** 6))
        # a modded match is never probed at all
        game["probe_attempts"] = 0
        game["probe_done"] = False
        game["incompatible"] = "Soku2 version 2.4a"
        self.assertEqual([], self.hub.probe_candidates(time.monotonic() + 10 ** 6))

    def test_probe_pool_limits_concurrent_probes(self):
        count = hub_module.PROBE_WORKERS + 3
        self.relay_port = free_udp_range(count)
        self.hub.ports = range(self.relay_port, self.relay_port + count)
        games = [dict(machine=index, generation=1, host="8.8.8.{:d}".format(index + 1), port=10800,
                      host_name="A", client_name="B") for index in range(1, count + 1)]
        self.publish(6002, 100, games)
        self.assertEqual(count, len(self.hub.games))
        due = max(game["probe_after"] for game in self.hub.games.values())
        first = self.hub.probe_candidates(due)
        self.assertEqual(hub_module.PROBE_WORKERS, len(first))
        self.hub.probe_inflight.update(key for key, _ in first)
        self.assertEqual([], self.hub.probe_candidates(due))

    def test_failed_probes_keep_the_match_listed_but_unverified(self):
        host_port = free_udp_port()
        self.publish(6002, 100, [dict(machine=1, generation=1, host="127.0.0.1", port=host_port,
                                      host_name="Host", client_name="Guest")])
        key = next(iter(self.hub.games))
        self.assertEqual(0, hub_module.HIDE_AFTER_FAILURES)
        # failing probes record the failure but never empty the hostlist: most
        # matches are announced through a lobby relay the hub cannot reach, and
        # the client reaches the host through that same relay
        for _ in range(5):
            self.hub.record_probe_result(key, None, False)
        self.assertEqual(5, self.hub.games[key]["probe_failures"])
        self.assertTrue(self.hub.games[key]["spectatable"])
        self.assertEqual(1, len(self.hub.list_games()))
        self.assertFalse(self.hub.list_games()[0]["verified"])
        # a probe that reaches INIT_SUCCESS (no characters yet: still in the
        # character select screen) marks the entry verified
        self.hub.record_probe_result(key, None, True)
        self.assertEqual(1, len(self.hub.list_games()))
        self.assertTrue(self.hub.list_games()[0]["verified"])
        self.assertEqual(0, self.hub.games[key]["probe_failures"])
        self.assertFalse(self.hub.games[key]["probe_done"])
        # characters from a probe are stored as well
        self.hub.record_probe_result(key, ("reimu", "marisa"), True)
        self.assertEqual(("reimu", "marisa"),
                         (self.hub.games[key]["host_character"], self.hub.games[key]["client_character"]))
        self.assertTrue(self.hub.games[key]["probe_done"])
        # a real spectator session reaching INIT_SUCCESS verifies the entry too
        self.hub.games[key]["verified"] = False
        viewer = ("1.2.3.4", 5555)
        upstream = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        upstream.bind(("127.0.0.1", host_port))
        self.hub.games[key]["viewers"][viewer] = dict(
            upstreams={socket.AF_INET: upstream}, last=time.monotonic(), actual_targets={},
            pending_route=None, last_sent_route=self.hub.games[key]["port"],
            handshake_started=None, spectator_ready=False, last_init=None, first_hello=None,
            last_hello=None, root_hello_response=True, fallback_used=False, root_progress=False,
            map_hops=0, map_switched=False)
        self.hub.selector.register(upstream, selectors.EVENT_READ,
                                   ("upstream", key, viewer, socket.AF_INET))
        upstream.sendto(b"\x06accepted", upstream.getsockname())
        self.hub.receive_upstream(key, viewer, socket.AF_INET)
        self.assertTrue(self.hub.games[key]["verified"])
        self.assertEqual(0, self.hub.games[key]["probe_failures"])
        self.assertEqual(1, len(self.hub.list_games()))

    def test_optional_failure_limit_still_hides_entries(self):
        # HIDE_AFTER_FAILURES is a tuning knob: with a positive value the old
        # behaviour (hide after that many consecutive failures) comes back.
        original = hub_module.HIDE_AFTER_FAILURES
        hub_module.HIDE_AFTER_FAILURES = 3
        try:
            self.publish(6002, 100, [dict(machine=1, generation=1, host="127.0.0.1",
                                          port=free_udp_port(),
                                          host_name="Host", client_name="Guest")])
            key = next(iter(self.hub.games))
            for _ in range(2):
                self.hub.record_probe_result(key, None, False)
            self.assertEqual(1, len(self.hub.list_games()))
            self.hub.record_probe_result(key, None, False)
            self.assertFalse(self.hub.games[key]["spectatable"])
            self.assertEqual([], self.hub.list_games())
            # and it comes back as soon as a probe succeeds
            self.hub.record_probe_result(key, None, True)
            self.assertEqual(1, len(self.hub.list_games()))
        finally:
            hub_module.HIDE_AFTER_FAILURES = original

    def test_ipv6_is_used_when_no_ipv4_endpoint_exists(self):
        try:
            root = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
            root.bind(("::1", 0))
        except OSError:
            self.skipTest("IPv6 loopback unavailable")
        with root, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as fallback, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as viewer:
            fallback.bind(("127.0.0.1", 0))
            viewer.bind(("127.0.0.1", 0))
            fallback.settimeout(0.1)
            root.settimeout(1)
            self.publish(6002, 100, [dict(machine=1, generation=1,
                host="not-an-ip", port=fallback.getsockname()[1],
                ipv6="::1", port6=root.getsockname()[1],
                host_name="Host", client_name="Guest")])
            key = next(iter(self.hub.games))
            hello = b"\x01" + hub_module.sockaddr(("43.136.23.115", self.relay_port)) * 2 + bytes.fromhex("000000bc")
            viewer.sendto(hello, ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            _, upstream = root.recvfrom(100)
            root.sendto(b"\x03", upstream)
            self.hub.receive_upstream(key, viewer.getsockname(), socket.AF_INET6)
            with self.assertRaises(socket.timeout):
                fallback.recvfrom(100)

    def test_failed_real_handshake_keeps_match_listed_for_debugging(self):
        game = dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                    host_name="Host", client_name="Guest")
        self.publish(6002, 100, [game])
        key = next(iter(self.hub.games))
        self.hub.games[key]["viewers"][("1.2.3.4", 12345)] = dict(
            upstreams={socket.AF_INET: socket.socket(socket.AF_INET, socket.SOCK_DGRAM)},
            last=time.monotonic(),
            actual_targets={}, pending_route=None, last_sent_route=self.relay_port,
            handshake_started=0, spectator_ready=False, last_init=None,
            first_hello=None, last_hello=None, root_hello_response=False,
            fallback_used=False, root_progress=False)
        viewer = self.hub.games[key]["viewers"][("1.2.3.4", 12345)]
        self.hub.selector.register(viewer["upstreams"][socket.AF_INET], 1,
                                   ("upstream", key, ("1.2.3.4", 12345), socket.AF_INET))
        self.hub.cleanup(time.monotonic())
        self.assertTrue(self.hub.games[key]["spectatable"])
        self.assertEqual(1, len(self.hub.list_games()))

    def test_udp_payload_is_forwarded_both_ways_unchanged(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as host, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as viewer:
            host.bind(("127.0.0.1", 0))
            viewer.bind(("127.0.0.1", 0))
            host.settimeout(1)
            viewer.settimeout(1)
            game = dict(machine=1, generation=1, host="127.0.0.1",
                        port=host.getsockname()[1], host_name="甲", client_name="乙")
            self.publish(6002, 100, [game])
            viewer.sendto(b"\x01\x02hello", ("127.0.0.1", self.relay_port))
            key = next(iter(self.hub.games))
            self.hub.receive_viewer(key)
            packet, upstream_address = host.recvfrom(100)
            self.assertEqual(b"\x01\x02hello", packet)
            host.sendto(b"\xffreply", upstream_address)
            self.hub.receive_upstream(key, viewer.getsockname())
            packet, relay_address = viewer.recvfrom(100)
            self.assertEqual(b"\xffreply", packet)
            self.assertEqual(self.relay_port, relay_address[1])
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as alternate_host_port:
                alternate_host_port.bind(("127.0.0.1", 0))
                alternate_host_port.sendto(b"alternate", upstream_address)
                self.hub.receive_upstream(key, viewer.getsockname())
                self.assertEqual(b"alternate", viewer.recvfrom(100)[0])

    def test_redirect_and_child_punch_stay_inside_relay(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as host, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as child, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as child_reply, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as viewer:
            for sock in (host, child, child_reply, viewer):
                sock.bind(("127.0.0.1", 0))
                sock.settimeout(1)
            self.relay_port = free_udp_range(3)
            self.hub.ports = range(self.relay_port, self.relay_port + 3)
            self.publish(6002, 100, [dict(machine=1, generation=1,
                                            host="127.0.0.1", port=host.getsockname()[1],
                                            host_name="Host", client_name="Guest")])
            key = next(iter(self.hub.games))
            viewer_address = viewer.getsockname()
            upstream_address = None
            viewer.sendto(b"\x01" + hub_module.sockaddr(("43.136.23.115", self.relay_port)) * 2
                          + b"\x00\x00\x00\xbc", ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            _, upstream_address = host.recvfrom(100)
            host.sendto(b"\x03", upstream_address)
            self.hub.receive_upstream(key, viewer_address)
            self.assertEqual(b"\x03", viewer.recvfrom(100)[0])

            viewer.sendto(b"\x05request", ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            host.recvfrom(100)
            redirect_extra = bytes.fromhex("000040c00000a0c0")
            redirect = (b"\x08" + (1).to_bytes(4, "little") +
                        hub_module.sockaddr(child.getsockname())[:8] + redirect_extra + b"\x00" * 48)
            host.sendto(redirect, upstream_address)
            self.hub.receive_upstream(key, viewer_address)
            rewritten, source = viewer.recvfrom(100)
            self.assertEqual(self.relay_port, source[1])
            self.assertEqual(2, len(self.hub.games[key]["routes"]),
                             (list(self.hub.games[key]["routes"]), list(self.hub.ports),
                              child.getsockname(), self.hub.allow_private_targets))
            child_relay = hub_module.parse_sockaddr(rewritten[5:21])
            self.assertEqual("43.136.23.115", child_relay[0])
            self.assertNotEqual(self.relay_port, child_relay[1])
            self.assertEqual(redirect_extra, rewritten[13:21])

            punch_hello = (b"\x01" + hub_module.sockaddr(("43.136.23.115", self.relay_port))
                           + hub_module.sockaddr(child_relay) + b"\x00\x00\x00\xbc")
            viewer.sendto(punch_hello, ("127.0.0.1", self.relay_port))
            self.hub.receive_viewer(key)
            forwarded, _ = host.recvfrom(100)
            self.assertEqual(host.getsockname(), hub_module.parse_sockaddr(forwarded[1:17]))
            self.assertEqual(child.getsockname(), hub_module.parse_sockaddr(forwarded[17:33]))

            # NAT may change the child's source port after the parent's PUNCH.
            child_reply.sendto(b"\x03", upstream_address)
            self.hub.receive_upstream(key, viewer_address)
            packet, source = viewer.recvfrom(100)
            self.assertEqual(b"\x03", packet)
            self.assertEqual(child_relay[1], source[1])

            viewer.sendto(b"\x05child", ("127.0.0.1", child_relay[1]))
            self.hub.receive_viewer(key, child_relay[1])
            self.assertEqual(b"\x05child", child_reply.recvfrom(100)[0])
            child_reply.sendto(b"\x06accepted", upstream_address)
            self.hub.receive_upstream(key, viewer_address)
            packet, source = viewer.recvfrom(100)
            self.assertEqual(b"\x06accepted", packet)
            self.assertEqual(child_relay[1], source[1])

            self.hub.games[key]["viewers"][viewer_address]["last"] = 0
            self.hub.games[key]["routes"][child_relay[1]]["last"] = 0
            self.hub.cleanup(time.monotonic())
            self.assertNotIn(child_relay[1], self.hub.games[key]["routes"])


if __name__ == "__main__":
    unittest.main()
