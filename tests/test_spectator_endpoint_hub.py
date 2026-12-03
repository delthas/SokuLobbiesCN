"""Optional 0.7.6.4 endpoints: old snapshots, late reports and privacy gates."""
import importlib.util
import socket
import struct
import zlib
import json
import urllib.error
from unittest.mock import MagicMock, patch
import time
import unittest
from pathlib import Path
from test_spectator_hub import free_udp_port, free_udp_range

spec = importlib.util.spec_from_file_location("spectator_protocol_hub", Path(__file__).resolve().parents[1] / "src/Server/spectator_protocol_hub.py")
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)


class EndpointHubTest(unittest.TestCase):
    def test_native_konni_parent_does_not_publish_child(self):
        self.hub.publish_konni_url = "https://example.invalid/games"
        game, session, incoming = self.verify_session()
        session.upstream_target = h.make_target("65.108.63.185", 50001)
        with patch.object(h.socket, "getaddrinfo", return_value=[
                (socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("65.108.63.185", 0))]), \
                patch.object(h.urllib.request, "urlopen") as http:
            self.assertTrue(self.hub._publish_verified_konni())
            http.assert_not_called()

    def test_import_konni_preserves_endpoint_and_metadata_without_session(self):
        remote = h.konni_api_entry(dict(started=True, host_name="RemoteH", client_name="RemoteC",
            ip="8.8.4.4:12345", host_country="jp", client_country="cn",
            host_character="reimu", client_character="cirno", message="original message",
            host_score=2, client_score=1, spectators=7))
        self.hub.konni_games = [remote, dict(remote)]
        self.assertEqual([remote], self.hub.list_games())
        self.assertEqual({}, self.hub.games)
        self.assertEqual("8.8.4.4:12345", self.hub.konni_games[0]["ip"])

    def test_import_konni_deduplicates_local_pair_in_either_seat_order(self):
        game, session, incoming = self.verify_session()
        remote = h.konni_api_entry(dict(started=True, host_name="Guest", client_name="Host", ip="8.8.4.4:12345"))
        self.hub.konni_games = [remote]
        rows = self.hub.list_games()
        self.assertEqual(1, len(rows))
        self.assertEqual("43.136.23.115:" + str(game["port"]), rows[0]["ip"])

    def test_konni_uses_native_sjis_profiles_not_lobby_or_chinese_decoding(self):
        game, session, incoming = self.verify_session()
        success = bytearray(session.success)
        success[13:45] = "低手  lv2".encode("gbk").ljust(32, b"\0")
        session.success = bytes(success)
        self.assertEqual("ｵﾍﾊﾖ  lv2", self.hub._native_profile_name(session, "大厅昵称"))
        self.assertEqual(("ｵﾍﾊﾖ  lv2", "Guest"), self.hub._konni_profile_names(session))
        self.assertEqual("Host", game["host_name"])

    def test_import_konni_deduplicates_mixed_encodings_without_changing_display(self):
        game, session, incoming = self.verify_session()
        success = bytearray(session.success)
        success[13:45] = "低手".encode("gbk").ljust(32, b"\0")
        success[45:77] = "霊夢".encode("utf-8").ljust(32, b"\0")
        session.success = bytes(success)
        hosts, clients = self.hub._konni_profile_variants(session)
        for host in hosts:
            for client in clients:
                for first, second in ((host, client), (client, host)):
                    self.hub.konni_games = [h.konni_api_entry(dict(started=True,
                        host_name=first, client_name=second, ip="8.8.4.4:12345"))]
                    rows = self.hub.list_games()
                    self.assertEqual(1, len(rows), (first, second))
                    self.assertEqual(("Host", "Guest"), (rows[0]["host_name"], rows[0]["client_name"]))
        unrelated = h.konni_api_entry(dict(started=True, host_name="低手", client_name="Other", ip="8.8.4.4:12345"))
        self.hub.konni_games = [unrelated]
        self.assertIn(unrelated, self.hub.list_games())

    def test_konni_profile_variants_reject_incomplete_handshake(self):
        session = MagicMock(success=b"short")
        self.assertEqual((set(), set()), self.hub._konni_profile_variants(session))

    def test_konni_same_message_and_time_cannot_confirm_incomplete_or_unrelated_game(self):
        self.hub.publish_konni_url = "https://example.invalid/games"
        game, session, incoming = self.verify_session()
        session.konni_replay_seen = True
        session.konni_replay_endpoints.add("65.108.63.185:50001")
        game["konni_expected_message"] = "same message"
        valid = h.konni_api_entry(dict(started=True, host_name="Host", client_name="Guest",
            host_character="reimu", client_character="cirno", ip="65.108.63.185:50001",
            message="same message", start=game["start"]))
        response = MagicMock()
        with patch.object(h.urllib.request, "urlopen", return_value=response):
            for changes in ({"client_name": ""}, {"host_character": ""},
                            {"client_character": ""}, {"client_name": "Stranger"},
                            {"host_name": "Stranger"}, {"spectatable": False},
                            {"ip": "65.108.63.185:50002"}):
                response.__enter__.return_value.read.return_value = json.dumps([dict(valid, **changes)]).encode()
                self.assertIsNone(self.hub._konni_visible_entry(game, session), changes)
            response.__enter__.return_value.read.return_value = json.dumps([valid]).encode()
            self.assertEqual(valid, self.hub._konni_visible_entry(game, session))
            session.konni_replay_seen = False
            self.assertIsNone(self.hub._konni_visible_entry(game, session))

    def test_konni_schema_and_original_message_survive_start(self):
        expected = {
            "spectatable": bool, "started": bool, "ip": str,
            "host_name": str, "host_character": str, "host_country": str,
            "host_challonge": str, "client_name": str, "client_character": str,
            "client_country": str, "client_challonge": str, "ranked": bool,
            "autopunch": bool, "spectators": int, "start": int, "message": str,
        }
        self.assertTrue(self.hub.add_host(dict(host="8.8.8.8", port=10800,
            profile_name="Host", message="Original lobby description | ranked"), "test-source"))
        hosting, = self.hub.list_games()
        self.hub.verify_spectating = False
        self.publish()
        playing, = self.hub.list_games()
        for entry in (hosting, playing):
            for field, kind in expected.items():
                self.assertIsInstance(entry[field], kind, field)
            self.assertTrue(entry["ranked"])
        self.assertEqual(hosting["message"], playing["message"])
        self.publish()
        self.assertEqual(playing["start"], self.hub.list_games()[0]["start"])

    def verify_session(self):
        game, session, incoming = self.established_session()
        incoming(self.match_packet())
        replay = zlib.compress(struct.pack("<IIBBHH", 100, 0, 1, 2, 0, 0))
        incoming(b"\x0d\x09" + bytes([len(replay)]) + replay)
        return game, session, incoming

    def test_assisted_hello_after_monitor_redirect_stays_inside_the_hub(self):
        self.hub.publish_konni_url = "https://example.invalid/games"
        game, session, incoming = self.verify_session()
        key = next(iter(self.hub.games))
        viewer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        viewer.bind(("127.0.0.1", 0))
        viewer.settimeout(0.05)
        self.addCleanup(viewer.close)
        endpoint = ("127.0.0.1", game["port"])

        def exchange(packet):
            viewer.sendto(packet, endpoint)
            self.hub.receive_viewer(key)

        init = b"\x05" + bytes.fromhex("647365d9ffc46e488d7ca19231347295") + bytes(4) + b"\x28\x00" + bytes(42)
        exchange(init)
        redirect, _ = viewer.recvfrom(2048)
        child = h.parse_sockaddr(redirect[5:21])
        monitor = game["viewers"][session.address]
        upstream = monitor["upstreams"][socket.AF_INET]
        parent = (self.hub.public_ip, game["port"])
        targets_before = set(monitor["actual_targets"])
        exchange(b"\x01" + h.sockaddr(parent) + h.sockaddr(child) + bytes(4))
        self.assertEqual((b"\x03", ("127.0.0.1", child[1])), viewer.recvfrom(2048))
        # A forwarded request would create/change an upstream for this viewer.
        state = game["viewers"][viewer.getsockname()]
        self.assertEqual({}, state["upstreams"])
        self.assertEqual(targets_before, set(monitor["actual_targets"]))
        self.assertEqual(upstream, monitor["upstreams"][socket.AF_INET])
        exchange(b"\x01" + h.sockaddr(parent) + h.sockaddr(("8.8.8.8", 53)) + bytes(4))
        with self.assertRaises(socket.timeout): viewer.recvfrom(2048)
        self.assertEqual({}, state["upstreams"])

    def test_konni_registers_only_verified_relay_and_deduplicates_rematches(self):
        self.hub.publish_konni_url = "https://example.invalid/games"
        game, session, incoming = self.established_session()
        response = MagicMock()
        response.__enter__.return_value.getcode.return_value = 200
        visible = h.konni_api_entry(dict(started=True, host_name="Host", client_name="Guest", host_character="reimu", client_character="cirno", ip="65.108.63.185:50001", message="SokuLobbies spectator relay: Host vs Guest"))
        response.__enter__.return_value.read.side_effect = [b"", json.dumps([visible]).encode()]
        with patch.object(h.socket, "getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("65.108.63.185", 0))]), \
                patch.object(h.urllib.request, "urlopen", return_value=response) as put:
            self.assertFalse(self.hub._publish_verified_konni())
            put.assert_not_called()
            incoming(self.match_packet())
            replay = zlib.compress(struct.pack("<IIBBHH", 100, 0, 1, 2, 0, 0))
            incoming(b"\x0d\x09" + bytes([len(replay)]) + replay)
            session.konni_replay_seen = True  # Publisher observes an admitted downstream stream.
            session.konni_replay_endpoints.add("65.108.63.185:50001")
            self.assertTrue(self.hub._publish_verified_konni())
            request = put.call_args_list[0][0][0]
            self.assertEqual("PUT", request.get_method())
            payload = json.loads(request.data)
            self.assertEqual((self.hub.public_ip, game["port"]), (payload["host"], payload["port"]))
            self.assertEqual("Host", payload["profile_name"])
            self.assertEqual({"host", "port", "profile_name", "message"}, set(payload))
            self.assertEqual("SokuLobbies spectator relay: Host vs Guest", payload["message"])
            incoming(self.match_packet(7, 5, 2))
            self.assertFalse(self.hub._publish_verified_konni(time.monotonic() + 1))
            self.assertEqual(["PUT", "GET"], [call[0][0].get_method() for call in put.call_args_list])

    def test_konni_http_acceptance_is_not_visibility_and_confirmation_does_not_reput(self):
        self.hub.publish_konni_url = "https://example.invalid/games"
        game, session, incoming = self.verify_session()
        session.konni_replay_seen = True
        session.konni_replay_endpoints.add("65.108.63.185:50002")
        response = MagicMock()
        response.__enter__.return_value.getcode.return_value = 200
        visible = h.konni_api_entry(dict(started=True, host_name="Host", client_name="Guest", host_character="reimu", client_character="cirno", ip="65.108.63.185:50002", message="SokuLobbies spectator relay: Host vs Guest"))
        wrong = dict(visible, message="Previous hosting message")
        response.__enter__.return_value.read.side_effect = [b"", json.dumps([wrong]).encode(), json.dumps([visible]).encode()]
        with patch.object(h.socket, "getaddrinfo", return_value=[]), patch.object(h.urllib.request, "urlopen", return_value=response) as http:
            self.assertTrue(self.hub._publish_verified_konni())
            self.assertFalse(game.get("konni_published", False))
            self.assertTrue(self.hub._publish_verified_konni(time.monotonic() + 6))
            self.assertTrue(game["konni_published"])
            self.assertEqual(["PUT", "GET", "GET"], [call[0][0].get_method() for call in http.call_args_list])

    def test_konni_disappeared_or_overwritten_entry_is_republished_by_the_worker(self):
        self.hub.publish_konni_url = "https://example.invalid/games"
        game, session, incoming = self.verify_session()
        session.konni_replay_seen = True
        session.konni_replay_endpoints.add("65.108.63.185:50003")
        visible = h.konni_api_entry(dict(started=True, host_name="Host", client_name="Guest",
            host_character="reimu", client_character="cirno", ip="65.108.63.185:50003", message="SokuLobbies spectator relay: Host vs Guest"))
        overwritten = dict(visible, message="client hosting message")
        response = MagicMock()
        response.__enter__.return_value.getcode.return_value = 200
        response.__enter__.return_value.read.side_effect = [b"", json.dumps([visible]).encode(),
            json.dumps([overwritten]).encode(), json.dumps([overwritten]).encode(), b"", json.dumps([visible]).encode()]
        with patch.object(h.socket, "getaddrinfo", return_value=[]), patch.object(h.urllib.request, "urlopen", return_value=response) as http:
            self.hub._publish_verified_konni()
            self.assertTrue(game["konni_published"])
            self.hub._publish_verified_konni(time.monotonic() + 31)
            self.assertTrue(game["konni_published"])
            game["konni_missing_since"] = time.monotonic() - 121
            self.hub._publish_verified_konni(time.monotonic() + 47)
            self.assertFalse(game.get("konni_published", False))
            self.assertNotIn("konni_accepted_at", game)
            self.hub._publish_verified_konni(time.monotonic() + 53)
            self.assertTrue(game["konni_published"])
            self.assertEqual(["PUT", "GET", "GET", "GET", "PUT", "GET"],
                             [call[0][0].get_method() for call in http.call_args_list])

    def test_konni_mixed_profile_encodings_and_select_do_not_trigger_reput(self):
        self.hub.publish_konni_url = "https://example.invalid/games"
        game, session, incoming = self.verify_session()
        success = bytearray(session.success)
        success[13:45] = "低手".encode("gbk").ljust(32, b"\0")
        success[45:77] = "阿求".encode("gbk").ljust(32, b"\0")
        session.success = bytes(success)
        session.konni_replay_seen = True
        session.konni_replay_endpoints.add("65.108.63.185:50001")
        visible = h.konni_api_entry(dict(started=True, host_name="ｵﾍﾊﾖ", client_name="阿求",
            host_character="reimu", client_character="cirno", ip="65.108.63.185:50001",
            message="SokuLobbies spectator relay: Host vs Guest"))
        response = MagicMock()
        response.__enter__.return_value.getcode.return_value = 200
        response.__enter__.return_value.read.side_effect = [b"", json.dumps([visible]).encode(),
            json.dumps([dict(visible, host_character="", client_character="")]).encode(),
            b"[]", json.dumps([visible]).encode()]
        with patch.object(h.socket, "getaddrinfo", return_value=[]), patch.object(h.urllib.request, "urlopen", return_value=response) as http:
            for offset in (0, 31, 62, 93):
                self.hub._publish_verified_konni(time.monotonic() + offset)
                self.assertTrue(game["konni_published"])
            self.assertNotIn("konni_missing_since", game)
            self.assertEqual(["PUT", "GET", "GET", "GET", "GET"],
                             [call[0][0].get_method() for call in http.call_args_list])

    def test_existing_downstream_registration_is_reused_without_put(self):
        self.hub.publish_konni_url = "https://example.invalid/games"
        game, session, incoming = self.verify_session()
        session.konni_replay_seen = True
        session.children[65000] = dict(last=time.monotonic(), capacity=4)
        visible = dict(ip="65.108.63.185:50001")
        with patch.object(h.socket, "getaddrinfo", return_value=[]), \
                patch.object(self.hub, "_konni_visible_entry", return_value=visible), \
                patch.object(h.urllib.request, "urlopen") as http:
            self.hub._publish_verified_konni()
            http.assert_not_called()
            self.assertTrue(game["konni_published"])
            self.assertEqual(visible["ip"], game["konni_confirmed_endpoint"])

    def test_konni_response_from_retired_session_cannot_accept_the_new_session(self):
        self.hub.publish_konni_url = "https://example.invalid/games"
        game, session, incoming = self.verify_session()
        response = MagicMock()
        response.__enter__.return_value.getcode.return_value = 200
        replacement = MagicMock()
        def replace_during_http(_):
            game["session"] = replacement
            return b""
        response.__enter__.return_value.read.side_effect = replace_during_http
        try:
            with patch.object(h.socket, "getaddrinfo", return_value=[]), patch.object(h.urllib.request, "urlopen", return_value=response) as http:
                self.assertTrue(self.hub._publish_verified_konni())
                self.assertNotIn("konni_accepted_at", game)
                self.assertNotIn("konni_expected_message", game)
                self.assertFalse(game.get("konni_published", False))
                self.assertEqual(1, http.call_count)
        finally:
            game["session"] = session

    def test_konni_failure_does_not_break_viewing_or_bypass_backoff_and_privacy(self):
        self.hub.publish_konni_url = "https://example.invalid/games"
        game, session, incoming = self.verify_session()
        with patch.object(h.socket, "getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("65.108.63.185", 0))]), \
                patch.object(h.urllib.request, "urlopen", side_effect=urllib.error.URLError("offline")) as put:
            self.assertTrue(self.hub._publish_verified_konni())
            self.assertTrue(session.available)
            self.assertFalse(game.get("konni_published", False))
            self.assertFalse(self.hub._publish_verified_konni(time.monotonic() + 1))
            game["listed"] = False
            self.assertFalse(self.hub._publish_verified_konni(time.monotonic() + 100))
            self.assertEqual(1, put.call_count)

    def test_konni_parent_is_not_registered_back_as_its_own_child(self):
        self.hub.publish_konni_url = "https://example.invalid/games"
        game, session, incoming = self.verify_session()
        resolved = [(socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("127.0.0.1", 0))]
        with patch.object(h.socket, "getaddrinfo", return_value=resolved), patch.object(h.urllib.request, "urlopen") as http:
            self.assertTrue(self.hub._publish_verified_konni())
            http.assert_not_called()
            self.assertEqual(session.entry_target, game["konni_inherited_endpoint"])
            self.assertFalse(game.get("konni_published", False))

    def test_native_chain_counts_include_the_monitor_and_its_subtrees(self):
        game, session, incoming = self.verify_session()
        now = time.monotonic()
        session.children[65500] = dict(last=now, capacity=4)
        session.children[65501] = dict(last=now, capacity=7)
        session.next_chain = 0
        session.next_replay = now + 1
        with patch.object(session, "send") as send:
            session.tick(now)
            chain = b"\x04" + struct.pack("<I", 13)
            send.assert_any_call(chain, session.parent)
            send.assert_any_call(chain, 65500)
            send.assert_any_call(chain, 65501)

    def test_new_child_receives_its_requested_history_not_the_monitor_live_cursor(self):
        game, session, incoming = self.verify_session()
        now = time.monotonic()
        session.children[65000] = dict(last=now, capacity=4, replay_request=(0, 1))
        session.children[65001] = dict(last=now, capacity=4, replay_request=(900, 1))
        def replay(end):
            raw = struct.pack("<IIBB", end, 0, 1, 100) + bytes(200)
            packed = zlib.compress(raw)
            return b"\x0d\x09" + bytes([len(packed)]) + packed
        live, history = replay(1000), replay(100)
        with patch.object(session, "send") as send:
            incoming(live)
            self.assertEqual([(live, 65001)], [call[0] for call in send.call_args_list])
            send.reset_mock()
            incoming(history)
            self.assertEqual([(history, 65000)], [call[0] for call in send.call_args_list])
            send.reset_mock()
            incoming(live)
            send.assert_not_called()  # No outstanding downstream requests.

    def test_latest_state_probe_accepts_new_match_cursor_without_history_broadcast(self):
        game, session, incoming = self.verify_session()
        session.children[65000] = dict(last=time.monotonic(), capacity=4,
                                       replay_request=(0xffffffff, 0))
        session.children[65001] = dict(last=time.monotonic(), capacity=4)
        packed = zlib.compress(struct.pack("<IIBB", 300, 0, 1, 0))
        cursor = b"\x0d\x09" + bytes([len(packed)]) + packed
        with patch.object(session, "send") as send:
            incoming(session.match)
            self.assertIn("replay_request", session.children[65000])
            send.reset_mock()
            incoming(cursor)
            self.assertEqual([(cursor, 65000)], [call[0] for call in send.call_args_list])
            self.assertNotIn("replay_request", session.children[65000])


    def test_konni_entry_preserves_host_player_spectator_hops(self):
        self.hub.publish_konni_url = "https://example.invalid/games"
        game, session, incoming = self.verify_session()
        key = next(iter(self.hub.games))
        self.hub.konni_probe_ips = {"127.0.0.1"}
        viewer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        viewer.bind(("127.0.0.1", 0))
        viewer.settimeout(.1)
        self.addCleanup(viewer.close)
        def hello(port):
            endpoint = (self.hub.public_ip, port)
            viewer.sendto(b"\x01" + h.sockaddr(endpoint) * 2 + bytes(4), ("127.0.0.1", port))
            self.hub.receive_viewer(key, port)
            packet, source = viewer.recvfrom(2048)
            self.assertEqual(port, source[1])
            self.assertEqual(8, packet[0])
            return h.parse_sockaddr(packet[5:21])[1]
        player_port = hello(game["port"])
        self.assertTrue(game["routes"][player_port]["konni_parent"])
        spectator_port = hello(player_port)
        self.assertEqual(3, len({game["port"], player_port, spectator_port}))
        self.assertNotEqual(game["target"], game["routes"][spectator_port]["target"])
        state = game["viewers"][viewer.getsockname()]
        self.assertEqual({}, state["upstreams"])  # Discovery never opens a native game connection.
        viewer.sendto(b"\x04\x04\x00\x00\x00", ("127.0.0.1", player_port))
        self.hub.receive_viewer(key, player_port)
        self.assertEqual({}, state["upstreams"])  # Virtual player cannot relay back into the root.
        session.ever_verified = False
        viewer.sendto(b"\x04\x04\x00\x00\x00", ("127.0.0.1", player_port))
        self.hub.receive_viewer(key, player_port)
        self.assertEqual({}, state["upstreams"])  # Neither can a retired virtual player.

    def test_only_resolved_konni_viewer_may_use_legacy_spectator_id(self):
        self.hub.publish_konni_url = "https://example.invalid/games"
        game, session, incoming = self.verify_session()
        key = next(iter(self.hub.games))
        viewer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        viewer.bind(("127.0.0.1", 0))
        viewer.settimeout(0.05)
        self.addCleanup(viewer.close)
        legacy = b"\x05" + bytes.fromhex("647365d9ffc46e488d7ca19231347295") + bytes(4) + b"\x28\x00" + bytes(42)
        viewer.sendto(legacy, ("127.0.0.1", game["port"]))
        self.hub.receive_viewer(key)
        redirect, _ = viewer.recvfrom(2048)
        route = h.parse_sockaddr(redirect[5:21])[1]

        def pump():
            for _ in range(12):
                ready = self.hub.selector.select(0.005)
                if not ready: break
                for selected, _ in ready:
                    kind, *details = selected.data
                    if kind == "listener": self.hub.receive_viewer(*details)
                    elif kind == "session": session.receive(time.monotonic())
                    elif kind == "upstream": self.hub.receive_upstream(*details)

        viewer.sendto(legacy, ("127.0.0.1", route))
        pump()
        with self.assertRaises(socket.timeout): viewer.recvfrom(2048)
        self.hub.konni_probe_ips = {"127.0.0.1"}
        play = legacy[:25] + b"\x01" + legacy[26:]
        viewer.sendto(play, ("127.0.0.1", route))
        pump()
        with self.assertRaises(socket.timeout): viewer.recvfrom(2048)
        viewer.sendto(legacy, ("127.0.0.1", route))
        pump()
        self.assertEqual(session.success, viewer.recvfrom(2048)[0])

    def established_session(self):
        host = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host.bind(("127.0.0.1", 0))
        host.settimeout(1)
        self.addCleanup(host.close)
        self.entry.update(host="127.0.0.1", port=host.getsockname()[1])
        game = self.publish()
        key = next(iter(self.hub.games))
        now = time.monotonic()
        self.hub.tick_sessions(now)
        session = game["session"]
        session.tick(now)
        self.hub.receive_viewer(key)
        hello, upstream = host.recvfrom(2048)
        self.assertEqual(1, hello[0])

        def incoming(packet):
            host.sendto(packet, upstream)
            self.hub.receive_upstream(key, session.address)
            session.receive(time.monotonic())

        incoming(b"\x03")
        session.tick(time.monotonic())
        self.hub.receive_viewer(key)
        self.assertEqual(5, host.recvfrom(2048)[0][0])
        incoming(b"\x06" + bytes(4) + struct.pack("<IHH", 17, 68, 0) +
                 b"Host".ljust(32, b"\0") + b"Guest".ljust(32, b"\0") + bytes(4))
        return game, session, incoming

    def test_first_admission_requires_real_replay_but_rematch_keeps_listing(self):
        game, session, incoming = self.established_session()
        self.assertEqual([], self.hub.list_games())
        incoming(self.match_packet())
        self.assertEqual([], self.hub.list_games())
        replay = zlib.compress(struct.pack("<IIBBHH", 100, 0, 1, 2, 0, 0))
        incoming(b"\x0d\x09" + bytes([len(replay)]) + replay)
        self.assertTrue(session.available)
        self.assertEqual(1, len(self.hub.list_games()))
        incoming(self.match_packet(7, 5, 2))
        self.assertFalse(session.verified)  # The new match has no input yet.
        self.assertTrue(session.available)
        self.assertEqual(2, self.hub.list_games()[0]["host_score"])
        viewer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        viewer.bind(("127.0.0.1", 0))
        viewer.settimeout(1)
        self.addCleanup(viewer.close)
        endpoint = h.sockaddr((self.hub.public_ip, game["port"]))
        viewer.sendto(b"\x01" + endpoint * 2 + bytes(4), ("127.0.0.1", game["port"]))
        self.hub.receive_viewer(next(iter(self.hub.games)))
        redirect = viewer.recvfrom(2048)[0]
        self.assertEqual(b"\x08\x01\x00\x00\x00", redirect[:5])
        incoming(b"\x04\x00\x00\x00\x00")
        self.assertEqual(1, len(self.hub.list_games()))
        incoming(b"\x0b")
        self.assertFalse(session.available)
        self.assertEqual([], self.hub.list_games())

    def test_verified_parent_timeout_still_removes_listing(self):
        game, session, incoming = self.established_session()
        incoming(self.match_packet())
        replay = zlib.compress(struct.pack("<IIBBHH", 100, 0, 1, 2, 0, 0))
        incoming(b"\x0d\x09" + bytes([len(replay)]) + replay)
        self.assertTrue(session.available)
        session.tick(session.parent_last + 7)
        self.assertFalse(session.available)
        self.assertEqual([], self.hub.list_games())

    @staticmethod
    def match_packet(a=6, b=5, match=1):
        return b"\x0d\x04" + bytes([0, 0, a, 0, 0]) + bytes([16, 0, b, 0, 0]) + bytes(6) + bytes([match])

    def test_scores_from_variable_deck_match_and_live_sync(self):
        packet = self.match_packet()
        self.assertEqual((1, 0), h.parse_match_scores(packet))
        variable = b"\x0d\x04" + bytes([0, 0, 7, 20]) + bytes(40) + bytes([0]) + bytes([16, 0, 6, 3]) + bytes(6) + bytes([0]) + bytes(6) + b"\x01"
        self.assertEqual((2, 1), h.parse_match_scores(variable))
        self.assertIsNone(h.parse_match_scores(packet[:-1]))
        self.assertIsNone(h.parse_match_scores(self.match_packet(0, 1)))
        game = self.publish()
        h.Hub.record_match(game, packet, score_source=True)
        self.assertEqual((1, 0), (game["host_score"], game["client_score"]))
        h.Hub.record_match(game, b"\x21" + struct.pack("<HH", 2, 1), score_source=True)
        self.assertEqual((2, 1), (game["host_score"], game["client_score"]))
        h.Hub.record_match(game, b"\x21" + struct.pack("<HH", 9, 9))
        self.assertEqual((2, 1), (game["host_score"], game["client_score"]))
        h.Hub.record_match(game, self.match_packet(0, 1, 2), score_source=True)
        self.assertIsNone(game["host_score"])
        self.assertIsNone(game["client_score"])

    def test_score_fields_are_optional_and_visible_in_api(self):
        self.hub.verify_spectating = False
        game = self.publish()
        entry, = self.hub.list_games()
        self.assertFalse(entry["score_available"])
        self.assertIsNone(entry["host_score"])
        h.Hub.record_match(game, self.match_packet(5, 5), score_source=True)
        entry, = self.hub.list_games()
        self.assertTrue(entry["score_available"])
        self.assertEqual((0, 0), (entry["host_score"], entry["client_score"]))

    def setUp(self):
        first = free_udp_range(16)
        self.hub = h.Hub("127.0.0.1", "43.136.23.115", 0, free_udp_port(), first, first + 15,
                         allow_private_targets=True, verify_spectating=True)
        self.entry = dict(machine=1, generation=1, host="8.8.8.8", port=10800,
                          host_name="Host", client_name="Guest", game_id="6c7365d9ffc46e488d7ca19231347295")

    def tearDown(self):
        for key in list(self.hub.games):
            self.hub.close_game(key)
        self.hub.selector.close()
        self.hub.control.close()

    def publish(self):
        now = time.monotonic()
        self.hub.snapshots[6011] = (1, now, [self.entry])
        self.hub.sync_games(now)
        return next(iter(self.hub.games.values()))

    def test_old_snapshot_still_uses_original_ipv4(self):
        game = self.publish()
        self.assertEqual(h.make_target("8.8.8.8", 10800), game["target"])
        self.assertEqual([], game["candidate_targets"])
        self.assertTrue(game["listed"])

    def test_2p_ipv4_precedes_ipv6_and_duplicates_are_removed(self):
        self.entry.update(ipv6="2606:4700:4700::1111", port6=10800,
                          spectator_candidates=[dict(host="2606:4700:4700::1111", port=10800),
                                                dict(host="1.1.1.1", port=10900),
                                                dict(host="1.1.1.1", port=10900)])
        game = self.publish()
        self.assertEqual([h.make_target("1.1.1.1", 10900), h.make_target("2606:4700:4700::1111", 10800)], game["candidate_targets"])

    def test_private_and_invalid_reports_cannot_probe_internal_services(self):
        self.hub.allow_private_targets = False
        self.entry["spectator_candidates"] = [dict(host="127.0.0.1", port=80), dict(host="169.254.169.254", port=80),
                                               dict(host="::1", port=22), dict(host="example.com", port=80)]
        self.assertEqual([], self.publish()["candidate_targets"])

    def test_policy_opt_out_hides_game(self):
        self.entry["spectating_allowed"] = False
        self.assertFalse(self.publish()["listed"])
        self.assertEqual([], self.hub.list_games())

    def test_ipv6_only_primary_and_ipv4_backup(self):
        self.entry.update(host="", port=0, ipv6="2606:4700:4700::1111", port6=10800,
                          spectator_candidates=[dict(host="1.1.1.1", port=10900)])
        game = self.publish()
        self.assertEqual(socket.AF_INET6, game["target"][0])
        self.assertEqual(socket.AF_INET, game["candidate_targets"][0][0])


if __name__ == "__main__":
    unittest.main()
