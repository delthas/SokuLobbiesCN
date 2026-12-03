"""One shared hostlist and transparent spectator UDP relay for all lobby processes.

Lobby processes publish complete snapshots to loopback UDP/18081. The public
HTTP endpoint keeps the existing /games shape; each started game gets a public
UDP port. Game datagrams are passed through except for spectator-tree
HELLO/REDIRECT addresses used during hole punching.
"""

import argparse
import hmac
import ipaddress
import json
import os
import re
import selectors
import signal
import socket
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


SNAPSHOT_TTL = 12
VIEWER_TTL = 90
HOST_TTL = 900
# A native client can use its primary and auxiliary UDP sockets as distinct
# source endpoints during HELLO/NAT punching. Budget both per real watcher.
MAX_VIEWERS = 128
MAX_TOTAL_VIEWERS = 512
# Native spectator recvfrom uses a 0x400-byte buffer and rejects lengths over
# 0x3ff before dispatch (th123.exe 0x41dae5..0x41daef).
MAX_PACKET = 1023
# Each viewer can receive four candidates; this is a relay resource bound,
# not a maximum native tree depth.
MAX_ROUTES_PER_GAME = 1 + 4 * MAX_VIEWERS
KONNI_REFRESH_SECONDS = 30
KONNI_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
KONNI_URL = "https://konni.delthas.fr/games"
KONNI_PROBE_GAME_IDS = {
    bytes.fromhex("46c967c8acf2444db8b1eceed4d5404a"),
    bytes.fromhex("647365d9ffc46e488d7ca19231347295"),
}
PUT_TOKEN = "a4e9c701d83b4f2695ac7e1d0b38f642"
CHARACTER_NAMES = (
    "reimu", "marisa", "sakuya", "alice", "patchouli", "youmu", "remilia", "yuyuko", "yukari",
    "suika", "reisen", "aya", "komachi", "iku", "tenshi", "sanae", "cirno", "meiling",
    "utsuho", "suwako",
)
COUNTRY_NAMES = {
    "中国": "cn", "日本": "jp", "韩国": "kr", "朝鲜": "kp", "蒙古": "mn",
    "美国": "us", "加拿大": "ca", "墨西哥": "mx", "巴西": "br", "阿根廷": "ar",
    "智利": "cl", "秘鲁": "pe", "哥伦比亚": "co", "委内瑞拉": "ve",
    "英国": "gb", "法国": "fr", "德国": "de", "意大利": "it", "西班牙": "es",
    "葡萄牙": "pt", "荷兰": "nl", "比利时": "be", "卢森堡": "lu", "瑞士": "ch",
    "奥地利": "at", "瑞典": "se", "挪威": "no", "丹麦": "dk", "芬兰": "fi",
    "冰岛": "is", "爱尔兰": "ie", "俄罗斯": "ru", "乌克兰": "ua", "白俄罗斯": "by",
    "波兰": "pl", "捷克": "cz", "匈牙利": "hu", "罗马尼亚": "ro", "保加利亚": "bg",
    "希腊": "gr", "土耳其": "tr", "塞尔维亚": "rs", "克罗地亚": "hr",
    "斯洛伐克": "sk", "斯洛文尼亚": "si", "立陶宛": "lt", "拉脱维亚": "lv",
    "爱沙尼亚": "ee", "摩尔多瓦": "md", "以色列": "il", "沙特阿拉伯": "sa",
    "阿联酋": "ae", "卡塔尔": "qa", "科威特": "kw", "伊朗": "ir", "伊拉克": "iq",
    "印度": "in", "巴基斯坦": "pk", "孟加拉国": "bd", "斯里兰卡": "lk", "尼泊尔": "np",
    "哈萨克斯坦": "kz", "乌兹别克斯坦": "uz", "吉尔吉斯斯坦": "kg",
    "塔吉克斯坦": "tj", "土库曼斯坦": "tm", "阿富汗": "af",
    "越南": "vn", "泰国": "th", "缅甸": "mm", "柬埔寨": "kh", "老挝": "la",
    "马来西亚": "my", "新加坡": "sg", "印度尼西亚": "id", "菲律宾": "ph", "文莱": "bn",
    "澳大利亚": "au", "新西兰": "nz", "南非": "za", "埃及": "eg", "尼日利亚": "ng",
    "肯尼亚": "ke", "摩洛哥": "ma", "突尼斯": "tn", "阿尔及利亚": "dz",
}
REGION_SPECIAL = (("香港", "hk"), ("台湾", "tw"), ("澳门", "mo"))
JOIN_LINE = re.compile(
    r"^(.+) ([0-9a-fA-F:.]+)(?: \[([^\]]*)\])? "
    r"\([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{8}){3}\)"
    r"(?: <[^>]*>)?(?: \[[^\]]*\])? +has joined the lobby\.$")


def country_from_region(region):
    text = region.strip().strip("[]").strip()
    for dash in ("—", "－", "-", "–"):
        text = text.replace(dash, "–")
    first = text.split("–", 1)[0].strip()
    if first.startswith("中国"):
        rest = text[2:].lstrip(" –")
        return next((code for name, code in REGION_SPECIAL if rest.startswith(name)), "cn")
    for name, code in REGION_SPECIAL:
        if first.startswith(name):
            return code
    return next((code for name, code in COUNTRY_NAMES.items() if first.startswith(name)), "")


def parse_game_match(data):
    """Read both native variable-sized PlayerMatchData records without modifying UDP."""
    if len(data) < 19 or data[:2] != b"\x0d\x04":
        return None
    offset, characters = 2, []
    for _ in range(2):
        if offset + 5 > len(data):
            return None
        character, cards = data[offset], data[offset + 3]
        if character >= len(CHARACTER_NAMES):
            return None
        characters.append(CHARACTER_NAMES[character])
        offset += 5 + cards * 2
    return tuple(characters) if offset + 7 <= len(data) else None


def parse_match_scores(data):
    if not parse_game_match(data):
        return None
    offset, scores = 2, []
    for _ in range(2):
        scores.append(data[offset + 2])
        offset += 5 + data[offset + 3] * 2
    return tuple(score - 5 for score in scores) if all(score >= 5 for score in scores) else None


def authorized_put(header):
    return hmac.compare_digest(header or "", "Bearer " + PUT_TOKEN)


def konni_api_entry(values):
    """The same 16 common fields for Hosting and Playing; keep extensions."""
    entry = dict(spectatable=True, started=False, ip="", host_name="", host_character="",
                 host_country="", host_challonge="", client_name="", client_character="",
                 client_country="", client_challonge="", ranked=False, autopunch=False,
                 spectators=0, start=0, message="")
    entry.update(values)
    return entry


def rewrite_hello_target(data, relay, target):
    """Translate only embedded destinations pointing at this relay listener.

    Soku HELLO is 0x01 followed by two 16-byte sockaddr_in values. Leaving
    these as the relay address makes the real host treat a forwarded HELLO as
    a hole-punch request instead of a connection request.
    """
    return rewrite_hello_routes(data, {relay: target})


def sockaddr(address):
    return b"\x02\x00" + address[1].to_bytes(2, "big") + socket.inet_aton(address[0]) + b"\x00" * 8


def parse_sockaddr(data):
    if len(data) != 16 or data[:2] != b"\x02\x00":
        return None
    return socket.inet_ntoa(data[4:8]), int.from_bytes(data[2:4], "big")


def rewrite_hello_routes(data, routes):
    if len(data) != 37 or data[0] != 1:
        return data
    result = bytearray(data)
    translated_target = False
    translated = False
    for offset in (1, 17):
        address = parse_sockaddr(result[offset:offset + 16])
        if address in routes:
            result[offset:offset + 16] = sockaddr(routes[address])
            translated_target |= offset == 17
            translated = True
    if translated:
        # Aliases can collapse onto the same native endpoint on reconnect.
        # Normalize BOTH sockaddr_in values, including an untranslated one:
        # Swarm compares all 16 bytes, while native packets may leave sin_zero
        # uninitialized. Different padding must not turn a normal HELLO into
        # a request to punch Swarm's own relay address (not in its peer table).
        for offset in (1, 17):
            address = parse_sockaddr(result[offset:offset + 16])
            if address is not None:
                result[offset:offset + 16] = sockaddr(address)
    if translated_target and result[1:9] != result[17:25]:
        # Native HELLO carries either a relative return-port offset (<1024)
        # or an absolute port. Across a relay that hint belongs to the viewer's
        # socket, not our upstream socket. PUNCH must return to our source port.
        result[33:35] = b"\x00\x00"
    return bytes(result)


def rewrite_punch_routes(data, routes):
    if len(data) == 21 and data[0] == 2:
        address = parse_sockaddr(data[1:17])
        if address in routes:
            return data[:1] + sockaddr(routes[address]) + data[17:]
    return data


def is_init_request(data):
    # The native receiver checks size - 1 == uint16(data[21:23]) + 24.
    return (len(data) >= 25 and data[0] == 5 and
            len(data) == 25 + int.from_bytes(data[21:23], "little"))


def make_target(host, port):
    address = ipaddress.ip_address(host)
    if address.version == 4:
        return socket.AF_INET, str(address), port
    return socket.AF_INET6, str(address), port


def target_endpoint(target):
    return target[1], target[2]


def target_sockaddr(target):
    if target[0] == socket.AF_INET6:
        return target[1], target[2], 0, 0
    return target[1], target[2]


def source_endpoint(source):
    return source[0], source[1]


def open_upstream(target, bind="0.0.0.0"):
    upstream = socket.socket(target[0], socket.SOCK_DGRAM)
    try:
        # Match the IPv4 listener bind. On Windows a wildcard ephemeral socket
        # can otherwise overlap a later, specifically bound child listener.
        upstream.bind((bind if target[0] == socket.AF_INET else "::", 0))
    except OSError:
        upstream.close()
        raise
    upstream.setblocking(False)
    return upstream


class SpectatorSession:
    """One persistent, bounded spectator node, using the same relay as players.

    It does not simulate gameplay. Native replay responses are passed unchanged
    to downstream spectators, so occupying the parent's slot does not create a
    dead end in the spectator tree.
    """
    CHILD_LIMIT = 4

    def __init__(self, hub, key, game, now):
        self.hub, self.key, self.game = hub, key, game
        self.registration_id = "{}-{}".format(int(time.time() * 1000), game["port"])
        for field in ("konni_published", "konni_publish_after", "konni_publish_failures", "konni_accepted_at", "konni_expected_message", "konni_confirmed_endpoint", "konni_missing_since"):
            game.pop(field, None)
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.socket.bind(("127.0.0.1", 0))
            self.socket.setblocking(False)
            self.address = self.socket.getsockname()
            hub.selector.register(self.socket, selectors.EVENT_READ, ("session", key))
        except OSError:
            self.socket.close()
            raise
        self.root = self.target = game["port"]
        self.entry_target = game["target"]
        self.parent = None
        self.candidates = []
        self.independent_candidates = set()
        self.known_candidates = set()
        self.children = {}
        self.state, self.verified = "hello", False
        self.ever_verified = False
        self.konni_replay_seen = False
        self.konni_replay_endpoints = set()
        self.deadline, self.candidate_deadline = now + 25, now + 4.5
        self.next_send = self.next_chain = self.next_replay = now
        self.parent_last = now
        self.redirects = 0
        self.map_hops = 0
        self.next_map_punch = now
        self.retired_local_peers = set()
        self.success = self.match = None
        self.match_id, self.frame = 0, 0
        self.game_id = game["game_id"]
        self.send_error = False
        self.received = {}
        print("Spectator session {}: start guid={} target={}:{}".format(
            game["port"], self.game_id.hex(), game["target"][1], game["target"][2]), flush=True)

    @property
    def available(self):
        # Admission is verified once per live tree connection. A rematch
        # resets replay cursors, not the proven reachability of this parent.
        return self.ever_verified and self.state == "watch" and not self.send_error

    def send(self, data, port):
        if self.state == "closed" or port not in self.game["routes"]:
            return
        try:
            self.socket.sendto(data, (self.hub.bind if self.hub.bind != "0.0.0.0" else "127.0.0.1", port))
        except OSError:
            self.send_error, self.verified = True, False

    def hello(self, port, parent=None):
        address = (self.hub.public_ip, port)
        return b"\x01" + sockaddr((self.hub.public_ip, parent or port)) + sockaddr(address) + bytes(4)

    def retire_stale_local_peer(self, target, now):
        """A restarted monitor can be redirected to its own abandoned socket.

        Reclaim only an unbound local port, and send QUIT only to the current
        redirecting parent. Never chase it as a new spectator candidate.
        """
        viewer = self.game["viewers"].get(self.address)
        upstream = viewer and viewer["upstreams"].get(target[0])
        if not upstream:
            return False
        local_ip = upstream.getsockname()[0]
        route = self.game["routes"][self.target]
        parent = viewer["actual_targets"].get(self.target, route["target"])
        if local_ip in ("0.0.0.0", "::"):
            try:
                with socket.socket(target[0], socket.SOCK_DGRAM) as probe:
                    probe.connect(target_sockaddr(parent))  # Routing only; sends no datagram.
                    local_ip = probe.getsockname()[0]
            except OSError:
                return False
        local_ips = {local_ip, self.hub.public_ip} - {"0.0.0.0", "::"}
        if target[1] not in local_ips:
            return False
        if target in self.retired_local_peers:
            self.close("repeated stale local redirect")
            return True
        self.retired_local_peers.add(target)
        try:
            with socket.socket(target[0], socket.SOCK_DGRAM) as abandoned:
                # No SO_REUSEADDR: an active socket must never be impersonated.
                abandoned.bind(target_sockaddr((target[0], local_ip, target[2])))
                abandoned.sendto(b"\x0b", target_sockaddr(parent))
        except OSError:
            self.close("local redirect port not reclaimable")
            return True
        self.state, self.next_send = "init", now + 0.5
        self.candidate_deadline = min(self.deadline, now + 6)
        print("Spectator session {}: retired stale local peer port={}".format(
            self.game["port"], target[2]), flush=True)
        return True

    def close(self, reason="stopped"):
        if self.state == "closed":
            return
        # Send QUIT with the established upstream identity before destroying
        # it, rather than queuing a local packet that would create a new peer.
        viewer = self.game["viewers"].get(self.address)
        if viewer:
            for port in set(self.children) | {self.parent or self.target}:
                route = self.game["routes"].get(port)
                if route:
                    try:
                        target = viewer["actual_targets"].get(port, route["target"])
                        self.hub.send_upstream(self.key, self.address, viewer, target, b"\x0b")
                    except OSError:
                        pass
            self.hub.close_viewer(viewer)
            self.game["viewers"].pop(self.address, None)
        self.hub.selector.unregister(self.socket)
        self.socket.close()
        print("Spectator session {}: {} state={} target={} parent={} redirects={} received={}".format(
            self.game["port"], reason, self.state, self.target, self.parent, self.redirects, self.received), flush=True)
        self.state, self.verified = "closed", False

    def tick(self, now):
        if self.state == "closed":
            return
        if self.state != "watch":
            for target in self.game.get("candidate_targets", ()):
                if target in self.known_candidates or target == self.game["target"]:
                    continue
                self.known_candidates.add(target)
                route = self.hub.route_to_endpoint(self.key, target_endpoint(target),
                                                  self.game["viewers"].get(self.address))
                if route:
                    self.candidates.append(route["port"])
                    self.independent_candidates.add(route["port"])
        if self.send_error:
            return self.close("local UDP transport unavailable")
        for port, child in list(self.children.items()):
            if now - child["last"] > 6:
                self.send(b"\x0b", port)
                del self.children[port]
        if self.state != "watch":
            if now >= self.deadline:
                return self.close("handshake timeout")
            if now >= self.candidate_deadline:
                if not self.candidates:
                    return self.close("candidate timeout")
                self.target = self.candidates.pop(0)
                if self.target in self.independent_candidates:
                    self.parent = None
                    native = self.game["routes"][self.target]["target"]
                    if native == self.game["target"] or native in self.game.get("candidate_targets", ()):
                        self.entry_target = native
                self.state, self.next_send = "hello", now
                self.candidate_deadline = now + 4.5
            if now >= self.next_send:
                if self.state == "hello":
                    if self.parent and self.parent != self.target:
                        self.send(self.hello(self.target, self.parent), self.parent)
                    self.send(self.hello(self.target), self.target)
                else:
                    # Native spectator INIT: payload size 40 at +21, request
                    # type 0 at +25. Use the lobby's exact version GUID.
                    self.send(b"\x05" + self.game_id + bytes(4) + b"\x28\x00" +
                              bytes(42), self.target)
                self.next_send = now + 0.128
            if now >= self.next_map_punch:
                self.hub.punch_ipv6map(self)
                self.next_map_punch = now + 1
            return
        if now - self.parent_last > 6:
            return self.close("parent timed out")
        if now >= self.next_chain:
            # Native CHAIN is a subtree count: a spectator leaf advertises 4,
            # and each attached leaf adds 3. Zero is not a "do not redirect"
            # flag. Our upstream socket must accept redirected spectators too.
            count = self.CHILD_LIMIT - len(self.children) + sum(
                max(4, child["capacity"]) for child in self.children.values())
            chain = b"\x04" + min(count, 0xffffffff).to_bytes(4, "little")
            self.send(chain, self.parent)
            for port in self.children:
                self.send(chain, port)
            self.next_chain = now + 0.5
        if now >= self.next_replay:
            self.send(b"\x0e\x0b" + struct.pack("<IB", self.frame, self.match_id), self.parent)
            self.next_replay = now + 0.5

    def receive(self, now):
        try:
            data, source = self.socket.recvfrom(MAX_PACKET + 1)
        except OSError:
            return
        port = source[1]
        if (not 0 < len(data) <= MAX_PACKET or port not in self.game["routes"] or
                source[0] not in {"127.0.0.1", self.hub.bind}):
            return
        self.received[data[0]] = self.received.get(data[0], 0) + 1
        if data[0] == 1 and len(data) == 37:
            first, second = parse_sockaddr(data[1:17]), parse_sockaddr(data[17:33])
            if first and first == second:
                self.send(b"\x03", port)
            elif second and second[0] == self.hub.public_ip and second[1] in self.children:
                self.send(b"\x02" + sockaddr((self.hub.public_ip, port)) + bytes(4), second[1])
            return
        if data[0] == 2 and len(data) == 21:
            peer = parse_sockaddr(data[1:17])
            if peer and peer[0] == self.hub.public_ip:
                self.send(b"\x03", peer[1])
            return
        if data == b"\x03" and self.state == "hello" and port == self.target:
            self.state, self.next_send = "init", now
            self.candidate_deadline = min(self.deadline, now + 13)
            return
        if (data[:2] == b"\x36\x05" and len(data) >= 24 and
                self.state in ("hello", "init") and port == self.target):
            address = ipaddress.IPv6Address(data[6:22])
            target_port = int.from_bytes(data[22:24], "big")
            if (not target_port or address.is_multicast or address.is_unspecified or
                    not (address.is_global or self.hub.allow_private_targets)):
                return self.close("invalid IPv6Map handoff")
            if self.retire_stale_local_peer(make_target(str(address), target_port), now):
                return
            route = self.hub.route_to_endpoint(self.key, (str(address), target_port),
                                             self.game["viewers"].get(self.address))
            if route is None or self.map_hops >= 6:
                return self.close("IPv6Map handoff limit")
            if route["port"] == self.target:
                return
            self.map_hops += 1
            # Try advertised IPv4 endpoints (including 2P's Swarm mapping)
            # before following an IPv6-only child. Retain IPv6 as fallback.
            ipv4 = next((candidate for candidate in self.candidates
                         if self.game["routes"][candidate]["target"][0] == socket.AF_INET), None)
            if ipv4 is not None:
                self.candidates.remove(ipv4)
                if route["port"] not in self.candidates:
                    self.candidates.append(route["port"])
                self.independent_candidates.add(route["port"])
                self.parent, self.target = None, ipv4
                self.entry_target = self.game["routes"][ipv4]["target"]
                self.state, self.next_send, self.candidate_deadline = "hello", now, min(self.deadline, now + 4.5)
                return
            # IPv6Map REDIRECT needs its own IPv6 relay-assisted punch, not
            # an IPv4 assisted HELLO naming an unknown peer to Swarm.
            self.parent, self.target = None, route["port"]
            self.state, self.next_send = "init", now
            self.next_map_punch = now
            self.candidate_deadline = min(self.deadline, now + 13)
            print("Spectator session {}: IPv6Map handoff [{}]:{}".format(
                self.game["port"], address, target_port), flush=True)
            return
        if data[0] == 8 and len(data) == 69 and self.state in ("hello", "init") and port == self.target:
            self.redirects += 1
            candidates = [parse_sockaddr(data[5 + i * 16:21 + i * 16])
                          for i in range(min(4, int.from_bytes(data[1:5], "little")))]
            ports = list(dict.fromkeys(peer[1] for peer in candidates if peer and
                         peer[0] == self.hub.public_ip and peer[1] in self.game["routes"] and peer[1] != port))
            if not ports or self.redirects > 8:
                return self.close("no usable redirect")
            fallbacks = [candidate for candidate in self.candidates
                         if candidate in self.independent_candidates and candidate not in ports]
            self.parent, self.target, self.candidates = port, ports[0], ports[1:] + fallbacks
            self.state, self.next_send, self.candidate_deadline = "hello", now, now + 4.5
            return
        if data[0] == 6 and len(data) == 81 and self.state == "init" and port == self.target:
            self.success, self.parent = data, port
            self.state, self.parent_last = "watch", now
            self.next_chain = self.next_replay = now
            return
        if data[0] == 7 and self.state != "watch" and port == self.target:
            if len(data) == 5 and int.from_bytes(data[1:5], "little") == 1:
                # Lobby GameStart can precede the actual battle scene. Native
                # ERROR_GAME_STATE_INVALID is not spectating disabled; wait
                # within this same bounded handshake, without opening new peers.
                self.state, self.next_send = "init", now + 1
                return
            return self.close("INIT refused")
        if self.state != "watch":
            return
        if port == self.parent:
            replay_window = None
            if data == b"\x0b":
                return self.close("parent left")
            if len(data) == 5 and data[0] == 4:
                self.parent_last = now
                return
            if len(data) == 5 and data[0] == 0x21:
                self.hub.record_match(self.game, data, score_source=True)
                for child in self.children:
                    self.send(data, child)
                return
            if data[0] != 13 and data[0] not in (0x43, 0x6b):
                return
            self.parent_last = now
            characters = parse_game_match(data)
            if characters:
                offset = 2
                for _ in range(2):
                    offset += 5 + data[offset + 3] * 2
                new_match = data[offset + 6]
                if self.match_id != new_match:
                    self.match_id, self.frame, self.verified = new_match, 0, False
                self.match = data
                self.hub.record_match(self.game, data, score_source=True)
            elif data[:2] == b"\x0d\x09" and len(data) >= 4 and data[2] == len(data) - 3:
                try:
                    decoder = zlib.decompressobj()
                    payload = decoder.decompress(data[3:], 257)
                    if (decoder.eof and not decoder.unused_data and 10 <= len(payload) <= 256 and
                            payload[9] <= 100 and len(payload) == 10 + payload[9] * 2):
                        frame = int.from_bytes(payload[:4], "little")
                        replay_window = (payload[8], frame - payload[9], frame)
                        if self.match and payload[8] == self.match_id and frame > 0 and payload[9] > 0:
                            self.frame = max(self.frame, frame)
                            if not self.verified:
                                print("Spectator session {}: verified {} vs {}".format(
                                    self.game["port"], *characters_for(self.game)), flush=True)
                                viewer = self.game["viewers"].get(self.address, {})
                                route = self.game["routes"].get(self.parent, {})
                                parent = viewer.get("actual_targets", {}).get(self.parent, route.get("target"))
                                print("Spectator verified path session={} entry={} parent={} redirects={} parent_konni={}".format(
                                    self.registration_id, self.entry_target, parent, self.redirects,
                                    bool(parent and parent[1] in self.hub.konni_probe_ips)), flush=True)
                            self.verified = True
                            self.ever_verified = True
                except zlib.error:
                    pass
            for port, child in self.children.items():
                request = child.get("replay_request")
                if data[0] == 13:
                    if request is None:
                        continue
                    if characters:
                        if request[1] == self.match_id and request[0] != 0xffffffff:
                            continue
                    elif replay_window:
                        match_id, first_frame, end_frame = replay_window
                        latest = request[0] == 0xffffffff
                        if not latest and (request[1] != match_id or not first_frame <= request[0] <= end_frame):
                            continue
                    else:
                        continue
                    # A parent answers the requesting child, not every child.
                    # Broadcasting our monitor's live cursor to a new child
                    # can deliver frame N before its requested frame zero.
                    # Latest-state discovery may return MATCH followed by a
                    # replay cursor. UINT32_MAX is a sentinel, not a history
                    # offset; retain it across MATCH until the cursor arrives.
                    if not (characters and request[0] == 0xffffffff):
                        child.pop("replay_request", None)
                self.send(data, port)
                if replay_window:
                    peer = self.hub.konni_probe_address(self.key, self.game, port)
                    if peer:
                        self.konni_replay_seen = True
                        self.konni_replay_endpoints.add("{}:{}".format(*peer))
            return
        if is_init_request(data) and len(data) >= 26:
            konni_probe = (data[1:17] in KONNI_PROBE_GAME_IDS and
                           self.hub.is_konni_probe(self.key, self.game, port))
            if (data[1:17] != self.game_id and not konni_probe) or data[25] != 0:
                return
            if port not in self.children and len(self.children) >= self.CHILD_LIMIT:
                available = [(child["capacity"], peer) for peer, child in self.children.items()
                             if child["capacity"] > 0]
                minimum = min((capacity for capacity, _ in available), default=0)
                peers = [peer for capacity, peer in available if capacity == minimum][:4]
                self.send(b"\x08" + len(peers).to_bytes(4, "little") + b"".join(
                    sockaddr((self.hub.public_ip, peer)) for peer in peers).ljust(64, b"\x00"), port)
                return
            fresh = port not in self.children
            self.children.setdefault(port, dict(last=now, capacity=4))["last"] = now
            if fresh:
                print("Spectator child admitted session={} route={} guid={} konni={}".format(
                    self.registration_id, port, data[1:17].hex(),
                    self.hub.is_konni_probe(self.key, self.game, port)), flush=True)
            self.send(self.success, port)
            return
        child = self.children.get(port)
        if not child:
            return
        child["last"] = now
        if data == b"\x0b":
            del self.children[port]
        elif len(data) == 5 and data[0] == 4:
            child["capacity"] = min(int.from_bytes(data[1:5], "little"), 65535)
        elif data[:2] == b"\x0e\x0b" and len(data) == 7:
            child["replay_request"] = struct.unpack("<IB", data[2:])
            self.send(data, self.parent)


def characters_for(game):
    return game.get("host_character", "?"), game.get("client_character", "?")


class Hub:
    def __init__(self, bind, public_ip, http_port, control_port, first_port, last_port,
                 allow_private_targets=False, prefer_ipv6=False, konni_url=None,
                 player_log=None, geo_tool=None, geo_database=None, verify_spectating=False,
                 publish_konni_url=None, konni_entry="relay"):
        self.bind = bind
        self.public_ip = public_ip
        self.http_port = http_port
        self.control_port = control_port
        self.ports = range(first_port, last_port + 1)
        self.allow_private_targets = allow_private_targets
        self.prefer_ipv6 = prefer_ipv6
        self.konni_url = konni_url
        self.publish_konni_url = publish_konni_url
        self.konni_entry = konni_entry
        self.konni_probe_ips = set()
        self._konni_publish_after = 0
        self.verify_spectating = verify_spectating
        self._next_session_start = 0
        self.player_log, self.geo_tool, self.geo_database = player_log, geo_tool, geo_database
        self.player_ips, self.countries = {}, {}
        self._player_log_offset = None
        self._player_log_identity = None
        self._player_log_pending = b""
        self.selector = selectors.DefaultSelector()
        self.lock = threading.RLock()
        self.snapshots = {}
        self.games = {}
        self.hosts = {}
        self.konni_games = []
        self._share_konni_snapshots = False
        self._konni_fetch_lock = threading.Lock()
        self._konni_snapshots = {}
        self._last_konni_error = None
        self.last_put = {}
        self.upstream_endpoints = {}
        self.map_relay = None
        self.control = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.control.bind(("127.0.0.1", control_port))
        self.control.setblocking(False)
        self.selector.register(self.control, selectors.EVENT_READ, ("control", None))

    def close_game(self, key):
        game = self.games.get(key)
        if not game:
            return
        if game.get("session"):
            game["session"].close()
        self.games.pop(key, None)
        for viewer in game["viewers"].values():
            self.close_viewer(viewer)
        for route in game["routes"].values():
            self.selector.unregister(route["listener"])
            route["listener"].close()

    def close_viewer(self, viewer):
        for upstream in viewer["upstreams"].values():
            if upstream.family == socket.AF_INET:
                self.upstream_endpoints.pop(
                    make_target(self.public_ip, upstream.getsockname()[1]), None)
            self.selector.unregister(upstream)
            upstream.close()

    def consume_player_line(self, line):
        line = re.sub(r"^(?:\d+:)?\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},", "", line.strip())
        match = JOIN_LINE.fullmatch(line)
        if not match:
            return
        name, address, region = match.groups()
        try:
            address = str(ipaddress.ip_address(address))
        except ValueError:
            return
        with self.lock:
            if len(self.player_ips) >= 4096 and name not in self.player_ips:
                self.player_ips.pop(next(iter(self.player_ips)))
            self.player_ips[name] = address
            code = country_from_region(region or "")
            if code:
                if len(self.countries) >= 4096 and address not in self.countries:
                    self.countries.pop(next(iter(self.countries)))
                self.countries[address] = code

    def read_player_log(self):
        if not self.player_log:
            return
        try:
            with open(self.player_log, "rb") as handle:
                info = os.fstat(handle.fileno())
                identity = (info.st_dev, info.st_ino)
                if self._player_log_offset is None or identity != self._player_log_identity:
                    self._player_log_offset = max(0, info.st_size - 8 * 1024 * 1024)
                    self._player_log_pending = b""
                    self._player_log_identity = identity
                    # A bounded initial tail may begin in the middle of a row.
                    handle.seek(self._player_log_offset)
                    if self._player_log_offset:
                        handle.readline()
                        self._player_log_offset = handle.tell()
                if info.st_size < self._player_log_offset:
                    self._player_log_offset = 0
                    self._player_log_pending = b""
                handle.seek(self._player_log_offset)
                chunk = handle.read(8 * 1024 * 1024)
                self._player_log_offset = handle.tell()
        except OSError:
            return
        lines = (self._player_log_pending + chunk).split(b"\n")
        self._player_log_pending = lines.pop()[-8192:]
        for line in lines:
            self.consume_player_line(line.decode("utf-8", "replace"))

    def resolve_country(self, address):
        if not address:
            return ""
        with self.lock:
            if address in self.countries:
                return self.countries[address]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return ""
        code = ""
        if self.geo_tool and self.geo_database and ip.is_global and ip.version == 4:
            try:
                result = subprocess.run([self.geo_tool, "--file", self.geo_database, str(ip)],
                                        timeout=4, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                text = result.stdout.decode("utf-8", "replace")
                start, end = text.find("["), text.rfind("]")
                if result.returncode == 0 and 0 <= start < end:
                    code = country_from_region(text[start + 1:end])
            except (OSError, subprocess.SubprocessError):
                pass
        with self.lock:
            if len(self.countries) >= 4096 and address not in self.countries:
                self.countries.pop(next(iter(self.countries)))
            self.countries.setdefault(address, code)
            return self.countries[address]

    def refresh_countries(self):
        # Log reads and subprocesses run only in the metadata worker. Neither
        # HTTP list rendering nor UDP forwarding performs blocking geo lookups.
        self.read_player_log()
        with self.lock:
            pending = [(key, game["host_name"], game["client_name"],
                        game.get("host_ip") or self.player_ips.get(game["host_name"], ""),
                        game.get("client_ip") or self.player_ips.get(game["client_name"], ""))
                       for key, game in self.games.items()]
        for key, host, client, host_ip, client_ip in pending:
            host_code, client_code = self.resolve_country(host_ip), self.resolve_country(client_ip)
            with self.lock:
                game = self.games.get(key)
                if game and (game["host_name"], game["client_name"]) == (host, client):
                    game.update(host_country=host_code, client_country=client_code)

    def _metadata_loop(self):
        while True:
            self.refresh_countries()
            time.sleep(2)

    @staticmethod
    def record_match(game, data, score_source=False):
        if len(data) == 5 and data[0] == 0x21:
            if score_source:
                game["host_score"], game["client_score"] = struct.unpack("<HH", data[1:])
            return
        characters = parse_game_match(data)
        if characters:
            game["host_character"], game["client_character"] = characters
            if not score_source:
                return
            offset = 2
            for _ in range(2):
                offset += 5 + data[offset + 3] * 2
            match_id = data[offset + 6]
            if game.get("_score_match_id") != match_id:
                game["host_score"] = game["client_score"] = None
                game["_score_match_id"] = match_id
            scores = parse_match_scores(data)
            if scores is not None:
                game["host_score"], game["client_score"] = scores

    def upstream_for(self, key, address, viewer, target):
        family = target[0]
        upstream = viewer["upstreams"].get(family)
        if upstream is None:
            upstream = open_upstream(target, self.bind)
            viewer["upstreams"][family] = upstream
            self.selector.register(upstream, selectors.EVENT_READ,
                                   ("upstream", key, address, family))
            if family == socket.AF_INET:
                self.upstream_endpoints[make_target(self.public_ip, upstream.getsockname()[1])] = (key, address)
        return upstream

    def send_upstream(self, key, address, viewer, target, data):
        upstream = self.upstream_for(key, address, viewer, target)
        local = self.upstream_endpoints.get(target)
        local_game = local and self.games.get(local[0])
        local_viewer = local_game and local_game["viewers"].get(local[1])
        if local_viewer and local_viewer["session_target"] == viewer["session_target"]:
            # Two spectators on this relay can become parent and child. Their
            # advertised endpoints are our public upstream ports; forwarding
            # internally avoids depending on cloud NAT public-IP hairpinning.
            self.forward_upstream(local[0], local[1], data,
                                  (self.public_ip, upstream.getsockname()[1]), target[0])
        elif local:
            # A different native host's endpoint is not part of this tree.
            return
        else:
            upstream.sendto(data, target_sockaddr(target))

    @staticmethod
    def note_peer(viewer, port, data):
        if data[0] == 6 or (data[0] == 4 and len(data) == 5) or data[0] in (13, 14):
            viewer.setdefault("peers", set()).add(port)
        if data[0] == 6 and viewer["pending_route"] == port:
            viewer["pending_route"] = None

    def retire_peer(self, key, address, port, reconnect=False):
        game = self.games[key]
        viewer = game["viewers"].get(address)
        if not viewer:
            return
        viewer.setdefault("peers", set()).discard(port)
        if reconnect:
            # Native parent QUIT starts a new handshake without closing the
            # spectator. Preserve its endpoint aliases and socket until TTL,
            # even if discovery no longer lists this match.
            return
        if viewer["pending_route"] == port:
            viewer["pending_route"] = None
        # QUIT retires a native peer, not its UDP transport. The native socket
        # can still answer a child's HELLO after the spectator returns to title.
        # Retain aliases (including learned NAT ports) and socket identity until
        # idle expiry so those follow-up handshakes remain transparent.

    def add_route(self, key, target, viewer=None):
        game = self.games[key]
        if viewer:
            for port, actual in viewer["actual_targets"].items():
                if actual == target and port in game["routes"]:
                    return game["routes"][port]
        for route in game["routes"].values():
            if route["target"] == target:
                return route
        if len(game["routes"]) >= MAX_ROUTES_PER_GAME:
            return None
        used = {route["port"] for item in self.games.values() for route in item["routes"].values()}
        for port in self.ports:
            if port in used:
                continue
            listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                listener.bind((self.bind, port))
            except OSError:
                listener.close()
                continue
            listener.setblocking(False)
            route = dict(port=port, listener=listener, target=target, last=time.monotonic())
            game["routes"][port] = route
            self.selector.register(listener, selectors.EVENT_READ, ("listener", key, port))
            return route
        return None

    def route_to_endpoint(self, key, address, viewer):
        if not address or not 1 <= address[1] <= 65535:
            return None
        if address[0] == self.public_ip and address[1] in self.games[key]["routes"]:
            return self.games[key]["routes"][address[1]]
        host = ipaddress.ip_address(address[0])
        if not (host.is_global or self.allow_private_targets):
            return None
        return self.add_route(key, make_target(*address), viewer)

    def sync_games(self, now):
        wanted = {}
        for lobby, (instance, timestamp, entries) in list(self.snapshots.items()):
            if now - timestamp > SNAPSHOT_TTL:
                del self.snapshots[lobby]
                continue
            for entry in entries:
                try:
                    target = None
                    try:
                        ipv4 = ipaddress.IPv4Address(entry["host"])
                        port = int(entry["port"])
                        if (ipv4.is_global or self.allow_private_targets) and 1 <= port <= 65535:
                            target = make_target(str(ipv4), port)
                    except (KeyError, ValueError, TypeError):
                        pass
                    if (target is None or self.prefer_ipv6) and entry.get("ipv6") and entry.get("port6"):
                        try:
                            ipv6 = ipaddress.IPv6Address(entry["ipv6"])
                            port6 = int(entry["port6"])
                            if (ipv6.is_global or self.allow_private_targets) and 1 <= port6 <= 65535:
                                target = make_target(str(ipv6), port6)
                        except (ValueError, TypeError):
                            # An invalid optional IPv6 endpoint must not hide a
                            # valid IPv4 game when IPv6 preference is enabled.
                            pass
                    if target is None:
                        continue
                    key = (lobby, instance, int(entry["machine"]), int(entry["generation"]))
                    try:
                        game_id = bytes.fromhex(str(entry.get("game_id") or ""))
                    except ValueError:
                        game_id = b""
                    if len(game_id) != 16:
                        game_id = b""
                    wanted[key] = (target, str(entry["host_name"])[:80],
                                   str(entry["client_name"])[:80],
                                   str(entry.get("host_ip") or ""), str(entry.get("client_ip") or ""), game_id, entry)
                except (KeyError, ValueError, TypeError):
                    continue
        for key in list(self.games):
            if key not in wanted:
                # Lobby discovery and an established native UDP session have
                # independent lifetimes. Hide stale entries, but let existing
                # viewers finish or reconnect with their original endpoints.
                self.games[key]["listed"] = False
                session = self.games[key].get("session")
                if session and not session.children:
                    session.close("discovery ended")
                if not self.games[key]["viewers"]:
                    self.close_game(key)
        used = {route["port"] for game in self.games.values() for route in game["routes"].values()}
        for key, (target, host_name, client_name, host_ip, client_ip, game_id, entry) in wanted.items():
            candidates = []
            raw_candidates = entry.get("spectator_candidates", [])
            if not isinstance(raw_candidates, list):
                raw_candidates = []
            for candidate in raw_candidates[:4] + [{"host": entry.get("ipv6"), "port": entry.get("port6")}]:
                try:
                    address = ipaddress.ip_address(candidate["host"])
                    port = int(candidate["port"])
                    if (not address.is_multicast and not address.is_unspecified and
                            (address.is_global or self.allow_private_targets) and 0 < port <= 65535):
                        endpoint = make_target(str(address), port)
                        if endpoint != target and endpoint not in candidates:
                            candidates.append(endpoint)
                except (KeyError, ValueError, TypeError):
                    pass
            candidates.sort(key=lambda endpoint: endpoint[0] != socket.AF_INET)
            allowed = entry.get("spectating_allowed", True) is True
            registration = self.hosts.pop(target_endpoint(target), None)
            old_game = self.games.get(key, {})
            message = str(entry.get("message") or (registration or {}).get("message") or
                          old_game.get("message") or "SokuLobbies spectator relay: {} vs {}".format(host_name, client_name))[:160]
            ranked = entry.get("ranked", (registration or {}).get("ranked", old_game.get("ranked", False))) is True
            metadata = dict(message=message, ranked=ranked,
                            host_challonge=str(entry.get("host_challonge", old_game.get("host_challonge", "")))[:80],
                            client_challonge=str(entry.get("client_challonge", old_game.get("client_challonge", "")))[:80])
            if key in self.games:
                game = self.games[key]
                game.update(metadata)
                if game.get("candidate_targets") != candidates:
                    old_session = game.get("session")
                    if old_session and old_session.state == "closed" and allowed:
                        game["session"], game["session_attempted"] = None, False
                game["candidate_targets"] = candidates
                if not allowed and game.get("session"):
                    game["session"].close("spectating disabled by player")
                if game["target"] != target:
                    for viewer in game["viewers"].values():
                        viewer["actual_targets"].setdefault(game["port"], game["target"])
                game.update(target=target, host_name=host_name, client_name=client_name,
                            host_ip=host_ip, client_ip=client_ip,
                            game_id=game_id,
                            listed=allowed)
                game["routes"][game["port"]]["target"] = target
                continue
            for relay_port in self.ports:
                if relay_port in used:
                    continue
                listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    listener.bind((self.bind, relay_port))
                except OSError:
                    listener.close()
                    continue
                listener.setblocking(False)
                root_route = dict(port=relay_port, listener=listener, target=target,
                                  last=time.monotonic())
                game = dict(port=relay_port, listener=listener, target=target,
                            host_name=host_name, client_name=client_name,
                            host_ip=host_ip, client_ip=client_ip,
                            game_id=game_id, session=None, session_attempted=False,
                            viewers={}, listed=allowed, candidate_targets=candidates,
                            routes={relay_port: root_route})
                game.update(metadata, start=int(time.time()))
                self.games[key] = game
                self.selector.register(listener, selectors.EVENT_READ, ("listener", key, relay_port))
                used.add(relay_port)
                break

    def receive_control(self):
        data, address = self.control.recvfrom(65536)
        if address[0] != "127.0.0.1" or len(data) > 60000:
            return
        try:
            snapshot = json.loads(data)
            lobby = int(snapshot["lobby"])
            instance = int(snapshot["instance"])
            entries = snapshot["games"]
            if not 1 <= lobby <= 65535 or not isinstance(entries, list) or len(entries) > 256:
                return
        except (ValueError, KeyError, TypeError):
            return
        with self.lock:
            self.snapshots[lobby] = (instance, time.monotonic(), entries)
            self.sync_games(time.monotonic())

    def receive_viewer(self, key, route_port=None):
        game = self.games.get(key)
        if not game:
            return
        route_port = game["port"] if route_port is None else route_port
        route = game["routes"].get(route_port)
        if not route:
            return
        try:
            data, address = route["listener"].recvfrom(MAX_PACKET + 1)
        except OSError:
            return
        if len(data) > MAX_PACKET or not data:
            return
        now = time.monotonic()
        viewer = game["viewers"].get(address)
        if viewer is None:
            if len(game["viewers"]) >= MAX_VIEWERS or sum(
                len(item["viewers"]) for item in self.games.values()
            ) >= MAX_TOTAL_VIEWERS:
                return
            viewer = dict(upstreams={}, last=now, actual_targets={}, advertised_targets={},
                          pending_route=None, last_sent_route=route_port, peers=set(),
                          session_target=game["target"])
            game["viewers"][address] = viewer
        viewer["last"] = now
        viewer["last_sent_route"] = route_port
        route["last"] = now
        session = game.get("session")
        if route.get("konni_parent"):
            if (address[0] not in self.konni_probe_ips or not self.verify_spectating or
                    not session or not session.available):
                return
        if (self.verify_spectating and session and session.available and
                address != session.address and
                (route_port == game["port"] or route.get("konni_parent"))):
            if route_port == game["port"] and address[0] in self.konni_probe_ips:
                # The published entry represents a busy host, not our existing
                # spectator. Preserve H -> C -> S instead of labelling S as C.
                # Konni obtains the opponent from that first redirect hop.
                parent = self.add_route(key, make_target(self.public_ip, game["port"]))
                if parent is None:
                    return
                parent["konni_parent"] = True
                if len(data) == 37 and data[0] == 1:
                    first, second = parse_sockaddr(data[1:17]), parse_sockaddr(data[17:33])
                    if first != second:
                        if (second == (self.public_ip, parent["port"]) and
                                (route_port, parent["port"]) in viewer["advertised_targets"]):
                            parent["listener"].sendto(b"\x03", address)
                            viewer["pending_route"] = parent["port"]
                        return
                elif not is_init_request(data):
                    return
                endpoint = (self.public_ip, parent["port"])
                viewer["advertised_targets"][(route_port, parent["port"])] = parent["target"]
                viewer["pending_route"] = parent["port"]
                route["listener"].sendto(b"\x08\x01\x00\x00\x00" + sockaddr(endpoint) + bytes(48), address)
                return
            # Publish our established spectator node, not another connection
            # to the original host. Its IPv4 upstream is a native tree peer
            # even when its own parent was reached over IPv6Map.
            direct_hello = False
            if len(data) == 37 and data[0] == 1:
                first, second = parse_sockaddr(data[1:17]), parse_sockaddr(data[17:33])
                direct_hello = bool(first and first == second)
                # Assist the monitor we advertised, not the original game host.
                if not direct_hello and first == (self.public_ip, route_port) and second:
                    advertised = viewer.get("advertised_targets", {}).get((route_port, second[1])) \
                        if second[0] == self.public_ip else None
                    monitor = game["viewers"].get(session.address)
                    upstream = monitor and monitor["upstreams"].get(socket.AF_INET)
                    child = game["routes"].get(second[1])
                    if (upstream and child and advertised == make_target(
                            self.public_ip, upstream.getsockname()[1])):
                        child["listener"].sendto(b"\x03", address)
                        viewer["pending_route"] = child["port"]
                if not direct_hello:
                    return
            if is_init_request(data) or direct_hello:
                # A busy native host redirects at HELLO, before INIT. Accepting
                # HELLO and redirecting only INIT is a different state transition
                # even if a normal game watcher happens to tolerate it.
                monitor = game["viewers"].get(session.address)
                upstream = monitor and monitor["upstreams"].get(socket.AF_INET)
                if upstream is None:
                    # IPv6-only parents still need a public IPv4 child entry.
                    if monitor is None:
                        return
                    upstream = self.upstream_for(key, session.address, monitor,
                                                 make_target(self.public_ip, game["port"]))
                endpoint = (self.public_ip, upstream.getsockname()[1])
                redirect = b"\x08\x01\x00\x00\x00" + sockaddr(endpoint) + bytes(48)
                viewer["pending_route"] = route_port
                self.forward_upstream(key, address, redirect,
                                      target_endpoint(route["target"]), route["target"][0])
                return
            if route.get("konni_parent"):
                return  # A virtual player is a gateway, never another relay loop.
        try:
            if len(data) == 37 and data[0] == 1:
                destination = parse_sockaddr(data[17:33])
                if destination and destination[0] == self.public_ip:
                    child_port = destination[1]
                    if child_port in game["routes"]:
                        viewer["pending_route"] = child_port
            elif is_init_request(data):
                viewer["pending_route"] = route_port
            routes = {
                (self.public_ip, port): target_endpoint(viewer["actual_targets"].get(port, item["target"]))
                for port, item in game["routes"].items()
                if viewer["actual_targets"].get(port, item["target"])[0] == socket.AF_INET
            }
            if len(data) == 37 and data[0] == 1:
                parent = parse_sockaddr(data[1:17])
                child = parse_sockaddr(data[17:33])
                if parent and child and parent != child:
                    # Assisted HELLO is interpreted by the parent, whose peer
                    # table uses its advertised REDIRECT addresses. A child's
                    # OLLEH may reveal a different NAT port to this viewer;
                    # that port is only for our direct transport to the child,
                    # not an identity the parent (notably Swarm) knows.
                    routes = {
                        (self.public_ip, port): target_endpoint(item["target"])
                        for port, item in game["routes"].items()
                        if item["target"][0] == socket.AF_INET
                    }
                    advertised = viewer.get("advertised_targets", {}).get((route_port, child[1])) \
                        if child[0] == self.public_ip else None
                    if advertised and advertised[0] == socket.AF_INET:
                        routes[child] = target_endpoint(advertised)
            data = rewrite_hello_routes(data, routes)
            data = rewrite_punch_routes(data, routes)
            target = viewer["actual_targets"].get(route_port, route["target"])
            if route_port in viewer.get("peers", ()):
                self.record_match(game, data)
            self.note_peer(viewer, route_port, data)
            self.send_upstream(key, address, viewer, target, data)
            if data == b"\x0b":
                self.retire_peer(key, address, route_port)
        except OSError:
            pass

    @staticmethod
    def route_for_source(game, viewer, source, opcode):
        pending = game["routes"].get(viewer["pending_route"])
        # OLLEH completes the currently selected candidate's punch, including a
        # changed NAT port. A delayed reply can come from another advertised
        # candidate; the native handshake adopts its observed endpoint.
        if opcode == 3 and pending and source[0] in {
                pending["target"][1],
                viewer["actual_targets"].get(pending["port"], pending["target"])[1]}:
            return pending
        # Prefer the exact endpoint learned from the child's punch response.
        for port, route in game["routes"].items():
            if target_endpoint(viewer["actual_targets"].get(port, route["target"])) == source_endpoint(source):
                return route
        return None

    def resolve_ipv6map_relay(self):
        try:
            endpoints = socket.getaddrinfo("v6relay.hagb.name", 12321,
                                           socket.AF_INET6, socket.SOCK_DGRAM)
            with self.lock:
                self.map_relay = make_target(endpoints[0][4][0], 12321)
            print("IPv6Map punch relay resolved", flush=True)
        except OSError as error:
            print("IPv6Map punch relay unavailable: {}".format(error), flush=True)

    def punch_ipv6map(self, session):
        viewer = session.game["viewers"].get(session.address)
        route = session.game["routes"].get(session.target)
        if not viewer or not route or not self.map_relay:
            return
        target = viewer["actual_targets"].get(session.target, route["target"])
        if target[0] != socket.AF_INET6:
            return
        try:
            upstream = self.upstream_for(session.key, session.address, viewer, target)
            upstream.sendto(b"\x36\x02\x00" + socket.inet_pton(socket.AF_INET6, target[1]) +
                            target[2].to_bytes(2, "big"), target_sockaddr(self.map_relay))
        except OSError:
            pass  # The bounded handshake timeout remains authoritative.

    def receive_ipv6map_relay(self, game, viewer, address, family, data, source):
        session = game.get("session")
        if (family != socket.AF_INET6 or not self.map_relay or
                make_target(source[0], source[1]) != self.map_relay):
            return False
        # Relay control packets must never reach game clients. Only the own
        # monitor may punch its selected candidate, preventing reflection.
        if not session or session.address != address or session.state not in ("hello", "init"):
            return True
        if len(data) != 21 or data[:2] != b"\x36\x03" or data[2] not in (0, 1):
            return True
        route = game["routes"].get(session.target)
        if not route:
            return True
        target = viewer["actual_targets"].get(session.target, route["target"])
        peer = make_target(str(ipaddress.IPv6Address(data[3:19])), int.from_bytes(data[19:21], "big"))
        if peer[0] != socket.AF_INET6 or peer[1] != target[1] or not peer[2]:
            return True
        upstream = viewer["upstreams"][family]
        try:
            upstream.sendto(b"\x36\x00", target_sockaddr(peer))
            if data[2] == 0:
                upstream.sendto(b"\x36\x02\x01" + data[3:21], target_sockaddr(self.map_relay))
            viewer["actual_targets"][session.target] = peer
        except OSError:
            pass
        return True

    def receive_upstream(self, key, address, family=None):
        game = self.games.get(key)
        viewer = game and game["viewers"].get(address)
        if not viewer:
            return
        try:
            if family is None:
                family = game["target"][0]
            data, source = viewer["upstreams"][family].recvfrom(MAX_PACKET + 1)
        except OSError:
            return
        if not self.receive_ipv6map_relay(game, viewer, address, family, data, source):
            self.forward_upstream(key, address, data, source, family)

    def forward_upstream(self, key, address, data, source, family):
        game = self.games.get(key)
        viewer = game and game["viewers"].get(address)
        if not viewer:
            return
        try:
            if not 0 < len(data) <= MAX_PACKET:
                return
            route = self.route_for_source(game, viewer, source, data[0])
            hello = len(data) == 37 and data[0] == 1
            if not route and (hello or is_init_request(data)):
                # The original client first sends a direct HELLO to each
                # candidate. Parent-assisted PUNCH may arrive later or be lost.
                route = self.route_to_endpoint(key, source_endpoint(source), viewer)
            if not route:
                return
            if hello:
                destinations = {}
                for offset in (1, 17):
                    endpoint = parse_sockaddr(data[offset:offset + 16])
                    destination = self.route_to_endpoint(key, endpoint, viewer)
                    if destination is None:
                        return
                    destinations[endpoint] = (self.public_ip, destination["port"])
                data = rewrite_hello_routes(data, destinations)
            elif data[0] == 8 and len(data) == 69:
                # REDIRECT contains a count followed by up to four sockaddr_in
                # candidates, which the native client tries in order.
                candidates = []
                advertised_targets = {
                    pair: target for pair, target in viewer.get("advertised_targets", {}).items()
                    if pair[0] != route["port"]
                }
                for index in range(min(int.from_bytes(data[1:5], "little"), 4)):
                    target = parse_sockaddr(data[5 + index * 16:21 + index * 16])
                    child = self.route_to_endpoint(key, target, viewer)
                    if child:
                        candidates.append(sockaddr((self.public_ip, child["port"])))
                        # The same route can adopt another NAT endpoint. Keep
                        # the exact identity advertised by each parent, rather
                        # than assuming its global route target is that identity.
                        advertised_targets[(route["port"], child["port"])] = make_target(*target)
                viewer["advertised_targets"] = advertised_targets
                # Compact unavailable candidates rather than leaking a direct
                # destination when the relay port pool is exhausted.
                data = (data[:1] + len(candidates).to_bytes(4, "little") +
                        b"".join(candidates).ljust(64, b"\x00"))
                viewer["pending_route"] = (parse_sockaddr(candidates[0])[1]
                                           if candidates else None)
            elif data[0] == 2 and len(data) == 21:
                # A spectator can itself become a parent in the native tree.
                # Its OLLEH response to this embedded peer must traverse us too.
                target = parse_sockaddr(data[1:17])
                peer = self.route_to_endpoint(key, target, viewer)
                if peer is None:
                    return
                data = data[:1] + sockaddr((self.public_ip, peer["port"])) + data[17:]
            elif data[0] == 3 and viewer["pending_route"] == route["port"]:
                # A punch can make the child answer from a different UDP port
                # than the one carried in REDIRECT. Keep this endpoint for the
                # rest of this viewer's session.
                viewer["actual_targets"][route["port"]] = make_target(*source_endpoint(source))
                viewer["pending_route"] = None
            self.note_peer(viewer, route["port"], data)
            if data[0] == 6:
                viewer["parent_route"] = route["port"]
            if viewer.get("parent_route") == route["port"]:
                self.record_match(game, data)
            route["listener"].sendto(data, address)
            viewer["last"] = route["last"] = time.monotonic()
            if data == b"\x0b":
                self.retire_peer(key, address, route["port"],
                                 reconnect=viewer.get("parent_route") == route["port"])
        except OSError:
            pass

    def cleanup(self, now):
        self.sync_games(now)
        self.tick_sessions(now)
        for key, game in self.games.items():
            for address, viewer in list(game["viewers"].items()):
                # Retries, CHAIN heartbeats and replay requests belong to the
                # native endpoints. Maintenance must never originate datagrams.
                if now - viewer["last"] > VIEWER_TTL:
                    self.close_viewer(viewer)
                    del game["viewers"][address]
            referenced = {viewer["last_sent_route"] for viewer in game["viewers"].values()}
            referenced.update(viewer["pending_route"] for viewer in game["viewers"].values())
            referenced.update(port for viewer in game["viewers"].values()
                              for port in viewer["actual_targets"])
            referenced.update(port for viewer in game["viewers"].values()
                              for port in viewer.get("peers", ()))
            for port, route in list(game["routes"].items()):
                if port != game["port"] and port not in referenced and now - route["last"] > VIEWER_TTL:
                    self.selector.unregister(route["listener"])
                    route["listener"].close()
                    del game["routes"][port]
                    for viewer in game["viewers"].values():
                        viewer["advertised_targets"] = {
                            pair: target for pair, target in viewer.get("advertised_targets", {}).items()
                            if port not in pair
                        }
        for key, entry in list(self.hosts.items()):
            if now - entry["last"] > HOST_TTL:
                del self.hosts[key]
        for key, game in list(self.games.items()):
            if not game["listed"] and not game["viewers"]:
                self.close_game(key)

    def list_games(self):
        with self.lock:
            result = []
            for key, game in self.games.items():
                if not game["listed"]:
                    continue
                session = game.get("session")
                if self.verify_spectating and (not session or not session.available):
                    continue
                result.append(dict(started=True, spectatable=True,
                                   host_challonge=game.get("host_challonge", ""), client_challonge=game.get("client_challonge", ""),
                                   ranked=game.get("ranked", False), autopunch=False,
                                   spectators=sum(1 for port in session.children if not self.is_konni_probe(key, game, port)) if session else 0,
                                   start=game.get("start", 0), message=game.get("message", ""),
                                   host_name=game["host_name"], client_name=game["client_name"],
                                   host_character=game.get("host_character", ""),
                                   client_character=game.get("client_character", ""),
                                   host_score=game.get("host_score"), client_score=game.get("client_score"),
                                   score_available=game.get("host_score") is not None and game.get("client_score") is not None,
                                   host_country=game.get("host_country", ""),
                                   client_country=game.get("client_country", ""),
                                   ip="{}:{}".format(self.public_ip, game["port"])))
            for entry in self.hosts.values():
                result.append(dict(started=False, host_name=entry["name"],
                                   host_country="", message=entry["message"],
                                   autopunch=entry.get("autopunch", False), ranked=entry.get("ranked", False),
                                   start=entry.get("start", 0),
                                   ip="{}:{}".format(entry["host"], entry["port"])))
            local_games = {
                frozenset((entry.get("host_name", ""), entry.get("client_name", "")))
                for entry in result if entry.get("started")
            }
            # Konni sees native game profile names, which can differ from the
            # lobby nicknames shown by our own list.
            for game in self.games.values():
                session = game.get("session")
                if game.get("listed") and session and session.available:
                    host_names, client_names = self._konni_profile_variants(session)
                    local_games.update(frozenset((host, client))
                                       for host in host_names for client in client_names)
            local_endpoints = {entry.get("ip") for entry in result}
            seen_remote = set()
            for entry in self.konni_games:
                key = frozenset((entry.get("host_name", ""), entry.get("client_name", "")))
                if entry.get("started") and key in local_games:
                    continue
                identity = (bool(entry.get("started")), key, entry.get("ip"))
                if entry.get("ip") in local_endpoints or identity in seen_remote:
                    continue
                seen_remote.add(identity)
                # Imported entries are display-only: retain their original
                # endpoint and metadata, never allocate a relay/session.
                result.append(dict(entry))
            return [konni_api_entry(entry) for entry in result]

    def tick_sessions(self, now):
        if not self.verify_spectating:
            return
        pending = sum(game.get("session") is not None and
                      game["session"].state in ("hello", "init") for game in self.games.values())
        for key, game in list(self.games.items()):
            session = game.get("session")
            if session:
                session.tick(now)
            elif (game["listed"] and game.get("game_id") and not game.get("session_attempted") and
                  pending < 2 and now >= self._next_session_start):
                try:
                    game["session"] = SpectatorSession(self, key, game, now)
                except OSError as error:
                    print("Spectator session {}: socket unavailable ({})".format(game["port"], error), flush=True)
                game["session_attempted"] = True
                self._next_session_start = now + 1
                pending += 1

    @staticmethod
    def _parse_konni_response(body):
        entries = json.loads(body.decode("utf-8"))
        if not isinstance(entries, list) or len(entries) > 4096:
            raise ValueError("Konni response must be a bounded JSON array")
        result = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if (not isinstance(entry.get("host_name"), str) or
                    not isinstance(entry.get("client_name", ""), str) or
                    not isinstance(entry.get("ip"), str)):
                continue
            if entry.get("started"):
                required = ("spectatable", "host_name", "client_name", "ip",
                            "host_character", "client_character", "host_country", "client_country")
            else:
                required = ("host_name", "host_country", "message", "autopunch", "ranked", "ip")
            if all(key in entry for key in required):
                result.append(entry)
        return result

    def is_konni_probe(self, key, game, port):
        return self.konni_probe_address(key, game, port) is not None

    def konni_probe_address(self, key, game, port):
        if not self.publish_konni_url:
            return None
        route = game["routes"].get(port)
        if not route:
            return None
        # Internal relay hops replace the wire source with one of our own
        # upstream ports. Recover the actual viewer, not its local alias.
        local = self.upstream_endpoints.get(route["target"])
        if local:
            return local[1] if local[0] == key and local[1][0] in self.konni_probe_ips else None
        return target_endpoint(route["target"]) if route["target"][1] in self.konni_probe_ips else None

    def _fetch_konni_entries(self, url):
        if not self._share_konni_snapshots:
            return self._request_konni_entries(url)
        # Share the same bounded result across import and publication. Failed
        # reads stay failures during backoff, so they cannot authorize a PUT.
        with self._konni_fetch_lock:
            now = time.monotonic()
            cached = self._konni_snapshots.get(url)
            if cached and now < cached[0]:
                if cached[2] is not None:
                    raise ValueError(cached[2])
                return cached[1]
            try:
                entries = self._request_konni_entries(url)
            except (OSError, ValueError) as error:
                self._konni_snapshots[url] = (time.monotonic() + 5, None, str(error))
                raise
            self._konni_snapshots[url] = (time.monotonic() + 3, entries, None)
            return entries

    def _request_konni_entries(self, url):
        request = urllib.request.Request(url, headers={
            "User-Agent": "SokuSpectatorHub/1", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(request, timeout=5) as response:
            body = response.read(KONNI_MAX_RESPONSE_BYTES + 1)
        if len(body) > KONNI_MAX_RESPONSE_BYTES:
            raise ValueError("Konni response exceeds size limit")
        entries = self._parse_konni_response(body)
        # An array of entirely unsupported rows isn't an empty list.
        if not entries and json.loads(body) != []:
            raise ValueError("Konni response contains no compatible entries")
        return entries

    def _konni_visible_entry(self, game, session, require_message=True):
        entries = self._fetch_konni_entries(self.publish_konni_url)
        if self.konni_entry == "relay" and not session.konni_replay_seen:
            # A matching old public entry is not evidence that Konni joined
            # this new relay session. Require actual downstream replay first.
            return None
        expected_message = game.get("konni_expected_message", game.get("message", ""))
        # Lobby names and native profile names can differ. Konni uses the latter
        # after it joins a match, so compare against the actual INIT profiles too.
        names = self._konni_profile_variants(session)
        if not all(names):
            return None
        def matches(entry):
            if not entry.get("started") or not entry.get("spectatable"):
                return False
            if require_message and expected_message and entry.get("message") != expected_message:
                return False
            if entry.get("host_name") not in names[0] or entry.get("client_name") not in names[1]:
                return False
            confirmed = entry.get("ip") == game.get("konni_confirmed_endpoint")
            if require_message and not confirmed and (not entry.get("host_character") or not entry.get("client_character")):
                return False
            if self.konni_entry == "relay" and entry.get("ip") not in session.konni_replay_endpoints:
                return False
            return bool(entry.get("ip"))
        return next((entry for entry in entries if matches(entry)), None)

    @staticmethod
    def _konni_profile_variants(session):
        """Use the same wire-byte aliases for confirmation and list deduplication.

        Decode each seat independently: the two players can use different
        locale encodings. Do not reinterpret already decoded HTTP JSON names.
        """
        if not session.success or len(session.success) != 81:
            return (set(), set())
        names = []
        for start in (13, 45):
            raw = session.success[start:start + 32].split(b"\x00", 1)[0]
            variants = {raw.decode("cp932", "replace")}
            for encoding in ("gbk", "utf-8"):
                try:
                    variants.add(raw.decode(encoding))
                except UnicodeDecodeError:
                    pass
            names.append(variants - {""})
        return tuple(names)

    @staticmethod
    def _konni_profile_names(session):
        if not session.success or len(session.success) != 81:
            return ("", "")
        return tuple(session.success[start:start + 32].split(b"\x00", 1)[0].decode(
            "cp932", "replace") for start in (13, 45))

    @staticmethod
    def _native_profile_name(session, fallback):
        # This is Konni-facing text only. The lobby's display names stay intact.
        return Hub._konni_profile_names(session)[0] or str(fallback)[:80]

    @staticmethod
    def _konni_registration_message(host_name, client_name):
        # Keep the original hosting metadata. Session IDs belong in diagnostics,
        # not in a message workaround for an unproven registrar deduplication.
        return "SokuLobbies spectator relay: {} vs {}".format(host_name, client_name)[:160]

    def _publish_verified_konni(self, now=None):
        """One bounded registration, never called on the UDP selector thread."""
        if not self.publish_konni_url or not self.verify_spectating:
            return False
        now = time.monotonic() if now is None else now
        with self.lock:
            if now < self._konni_publish_after:
                return False
            selected = next(((key, game, game.get("session")) for key, game in self.games.items()
                             if game["listed"] and game.get("session") and game["session"].available and
                             (self.konni_entry == "relay" or game["session"].entry_target[0] == socket.AF_INET) and
                             now >= game.get("konni_publish_after", 0)), None)
            if selected is None:
                return False
            key, game, session = selected
            if self.konni_entry == "relay":
                host, port = self.public_ip, game["port"]
            else:
                _, host, port = session.entry_target
            confirm_only = bool(game.get("konni_accepted_at"))
            profile_name = self._native_profile_name(session, game["host_name"])
            konni_message = game.get("message") or self._konni_registration_message(
                game["host_name"], game["client_name"])
            payload = json.dumps(dict(host=host, port=port,
                                      profile_name=profile_name,
                                      message=konni_message)).encode("utf-8")
            self._konni_publish_after = now + 1
            game["konni_publish_after"] = now + 15
        request = urllib.request.Request(self.publish_konni_url, data=payload, method="PUT",
                                         headers={"Content-Type": "application/json"})
        try:
            if not confirm_only:
                hostname = urllib.parse.urlsplit(self.publish_konni_url).hostname
                addresses = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_DGRAM)
                with self.lock:
                    self.konni_probe_ips = {str(ipaddress.ip_address(item[4][0])) for item in addresses}
                    if self.games.get(key) is not game or game.get("session") is not session:
                        return True
                    viewer = game["viewers"].get(session.address, {})
                    route = game["routes"].get(session.parent, {})
                    parent = getattr(session, "upstream_target", None) or viewer.get("actual_targets", {}).get(session.parent, route.get("target"))
                    if parent and parent[1] in self.konni_probe_ips:
                        # The client's independent registration already made
                        # Konni our parent. Registering a child back to Konni
                        # duplicates the same stream and can form relay loops.
                        game["konni_publish_after"] = time.monotonic() + 30
                        if game.get("konni_inherited_endpoint") != parent:
                            game["konni_inherited_endpoint"] = parent
                            print("Konni upstream reused session={} parent={}; no child re-registration".format(
                                session.registration_id, parent), flush=True)
                        return True
                # A native/client registration can already have joined our
                # monitor before this publisher runs. Reuse only an API entry
                # backed by replay delivered by this very session.
                has_children = bool(session.children) or getattr(session, "native_children", 0) > 0
                existing = self._konni_visible_entry(game, session) if session.konni_replay_seen and has_children else None
                if existing:
                    print("Konni existing downstream reused session={} endpoint={}".format(
                        session.registration_id, existing["ip"]), flush=True)
                else:
                    print("Konni automatic PUT session={} endpoint={}:{} profile={!r} message={!r}".format(
                        session.registration_id, host, port, profile_name, konni_message), flush=True)
                    with urllib.request.urlopen(request, timeout=20) as response:
                        if not 200 <= response.getcode() < 300:
                            raise ValueError("HTTP {}".format(response.getcode()))
                        body = response.read(4096).decode("utf-8", "replace").strip()
                        if body:
                            raise ValueError("HTTP accepted with message: " + body[:500])
                with self.lock:
                    if self.games.get(key) is not game or game.get("session") is not session:
                        print("Konni ignored PUT response for retired spectator session", flush=True)
                        return True
                    game["konni_accepted_at"] = time.monotonic()
                    game["konni_expected_message"] = konni_message
            visible = existing if not confirm_only and existing else self._konni_visible_entry(game, session)
            with self.lock:
                if self.games.get(key) is not game or game.get("session") is not session:
                    return True
            if visible is None:
                with self.lock:
                    if game.get("konni_published", False):
                        # A single empty/stale API snapshot is not a lost stream.
                        missing_since = game.setdefault("konni_missing_since", time.monotonic())
                        if time.monotonic() - missing_since < 120:
                            game["konni_publish_after"] = time.monotonic() + 15
                            return True
                        game.pop("konni_published", None)
                        game.pop("konni_accepted_at", None)
                        game["konni_publish_after"] = time.monotonic() + 5
                        print("Konni automatic entry disappeared session={}; republish scheduled".format(
                            session.registration_id), flush=True)
                        return True
                    if time.monotonic() - game["konni_accepted_at"] >= 60:
                        game.pop("konni_accepted_at", None)
                        raise ValueError("PUT accepted but no matching public-list entry after 60s")
                    game["konni_publish_after"] = time.monotonic() + 5
                if not confirm_only:
                    print("Konni automatic PUT accepted session={} endpoint={}:{}; public list pending".format(
                        session.registration_id, host, port), flush=True)
                return True
            with self.lock:
                if self.games.get(key) is game and game.get("session") is session:
                    game["konni_published"] = True
                    game["konni_confirmed_endpoint"] = visible["ip"]
                    game.pop("konni_missing_since", None)
                    game["konni_publish_failures"] = 0
                    game["konni_publish_after"] = time.monotonic() + 30
            print("Konni list confirmed session={} endpoint={}:{} -> {} ({} vs {})".format(
                session.registration_id, host, port, visible["ip"], game["host_name"], game["client_name"]), flush=True)
        except (OSError, ValueError, urllib.error.URLError) as error:
            message = str(error)
            if isinstance(error, urllib.error.HTTPError):
                try:
                    message += ": " + error.read(300).decode("utf-8", "replace")
                except OSError:
                    pass
            with self.lock:
                if self.games.get(key) is not game or game.get("session") is not session:
                    return True
                failures = game.get("konni_publish_failures", 0) + 1
                game["konni_publish_failures"] = failures
                delay = min(300, 15 * 2 ** min(failures - 1, 5))
                game["konni_publish_after"] = time.monotonic() + delay
            print("Konni native registration failed {}:{}; retry in {}s: {}".format(
                host, port, delay, message), flush=True)
        return True

    def _konni_publish_loop(self):
        while True:
            self._publish_verified_konni()
            time.sleep(1)

    def _refresh_konni(self):
        entries = self._fetch_konni_entries(self.konni_url)
        with self.lock:
            self.konni_games = entries
        if self._last_konni_error is not None:
            print("Konni list recovered ({} entries)".format(len(entries)), flush=True)
            self._last_konni_error = None

    def _konni_loop(self):
        while True:
            try:
                self._refresh_konni()
            except (OSError, ValueError, urllib.error.URLError) as error:
                message = str(error)
                if message != self._last_konni_error:
                    print("Konni list unavailable; keeping {} cached entries ({})".format(
                        len(self.konni_games), message), flush=True)
                    self._last_konni_error = message
            time.sleep(KONNI_REFRESH_SECONDS)

    def add_host(self, data, source):
        try:
            host = ipaddress.IPv4Address(data["host"])
            port = int(data["port"])
            if (not (host.is_global or self.allow_private_targets) or
                    host.is_multicast or host.is_unspecified or not 1 <= port <= 65535):
                return False
            name = str(data["profile_name"])[:80]
            message = str(data.get("message", ""))[:160]
            ranked = data.get("ranked", message.rsplit("|", 1)[-1].strip() == "ranked") is True
            autopunch = data.get("autopunch", False) is True
        except (KeyError, ValueError, TypeError):
            return False
        now = time.monotonic()
        with self.lock:
            if now - self.last_put.get(source, 0) < 15:
                return False
            self.last_put[source] = now
            for game in self.games.values():
                if target_endpoint(game["target"]) == (str(host), port):
                    game.update(message=message, ranked=ranked)
                    return True
            if len(self.hosts) >= 256 and (str(host), port) not in self.hosts:
                return False
            self.hosts[(str(host), port)] = dict(host=str(host), port=port, name=name,
                                                  message=message, last=now, ranked=ranked,
                                                  autopunch=autopunch,
                                                  start=self.hosts.get((str(host), port), {}).get("start", int(time.time())))
        return True

    def run(self):
        hub = self
        if self.verify_spectating:
            threading.Thread(target=self.resolve_ipv6map_relay, daemon=True).start()

        class Handler(BaseHTTPRequestHandler):
            def reply(self, status, value):
                body = json.dumps(value, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/capabilities":
                    return self.reply(200, {"managed_konni": bool(getattr(hub, "managed_konni", False))})
                if self.path != "/games":
                    self.reply(404, {})
                else:
                    self.reply(200, hub.list_games())

            def do_PUT(self):
                if self.path != "/games":
                    return self.reply(404, {})
                if not authorized_put(self.headers.get("Authorization")):
                    return self.reply(401, {"error": "Unauthorized"})
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 4096:
                        return self.reply(413, {})
                    data = json.loads(self.rfile.read(length))
                except (ValueError, TypeError):
                    return self.reply(400, {})
                accepted = hub.add_host(data, self.client_address[0])
                self.reply(200 if accepted else 400, {"managed_konni": True} if accepted and
                           getattr(hub, "managed_konni", False) else {})

            def log_message(self, fmt, *args):
                print("HTTP {} {}".format(self.client_address[0], fmt % args), flush=True)

        http = ThreadingHTTPServer((self.bind, self.http_port), Handler)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        if self.konni_url:
            threading.Thread(target=self._konni_loop, daemon=True).start()
        if self.publish_konni_url and self.verify_spectating:
            print("Konni verified {} entry publishing enabled: {}".format(self.konni_entry, self.publish_konni_url), flush=True)
            threading.Thread(target=self._konni_publish_loop, daemon=True).start()
        if self.player_log or self.geo_tool:
            threading.Thread(target=self._metadata_loop, daemon=True).start()
        print("Hostlist HTTP :{}; control 127.0.0.1:{}; relay UDP {}-{}".format(
            self.http_port, self.control_port, self.ports.start, self.ports.stop - 1), flush=True)
        next_cleanup = 0
        while True:
            for key, _ in self.selector.select(timeout=0.05 if self.verify_spectating else 1):
                kind, *details = key.data
                with self.lock:
                    if kind == "control":
                        self.receive_control()
                    elif kind == "listener":
                        self.receive_viewer(details[0], details[1])
                    elif kind == "session":
                        game = self.games.get(details[0])
                        if game and game.get("session") and game["session"].state != "closed":
                            game["session"].receive(time.monotonic())
                    else:
                        self.receive_upstream(details[0], details[1], details[2])
            with self.lock:
                now = time.monotonic()
                if now >= next_cleanup:
                    self.cleanup(now)
                    next_cleanup = now + 1
                else:
                    self.tick_sessions(now)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--public-ip", required=True)
    parser.add_argument("--http-port", type=int, default=5500)
    parser.add_argument("--control-port", type=int, default=18081)
    parser.add_argument("--first-port", type=int, default=5501)
    parser.add_argument("--last-port", type=int, default=5599)
    parser.add_argument("--prefer-ipv6", action="store_true",
                        help="Prefer the IPv6 transport extension over native IPv4")
    parser.add_argument("--allow-private-targets", action="store_true",
                        help="Allow private/loopback game targets for isolated local tests only")
    parser.add_argument("--konni-url", default=KONNI_URL,
                        help="Merge the existing Konni hostlist into /games")
    parser.add_argument("--no-konni", action="store_true",
                        help="Disable Konni hostlist mirroring")
    parser.add_argument("--publish-konni", action="store_true",
                        help="Register verified spectator entries with Konni")
    parser.add_argument("--konni-entry", choices=("relay", "native"), default="relay",
                        help="Publish our stable IPv4 gateway, or the original native IPv4 entry for diagnosis")
    parser.add_argument("--konni-publish-url", default=KONNI_URL,
                        help="Konni PUT endpoint, independent of hostlist mirroring")
    parser.add_argument("--player-log", help="Read player connection IPs/regions from this lobby log")
    parser.add_argument("--geo-tool", help="Local ips/qqwry executable for country flags")
    parser.add_argument("--geo-database", help="Local qqwry database for country flags")
    parser.add_argument("--verify-spectating", action="store_true",
                        help="List only games watched successfully by a persistent service spectator")
    args = parser.parse_args()
    if args.publish_konni and not args.verify_spectating:
        parser.error("--publish-konni requires --verify-spectating")
    hub = Hub(args.bind, args.public_ip, args.http_port, args.control_port,
        args.first_port, args.last_port, allow_private_targets=args.allow_private_targets,
        prefer_ipv6=args.prefer_ipv6,
        konni_url=None if args.no_konni else args.konni_url, player_log=args.player_log,
        geo_tool=args.geo_tool, geo_database=args.geo_database,
        verify_spectating=args.verify_spectating,
        publish_konni_url=args.konni_publish_url if args.publish_konni else None,
        konni_entry=args.konni_entry)
    def stop_service(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop_service)
    signal.signal(signal.SIGINT, stop_service)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, stop_service)
    try:
        hub.run()
    except KeyboardInterrupt:
        pass
    finally:
        with hub.lock:
            for key in list(hub.games):
                hub.close_game(key)
