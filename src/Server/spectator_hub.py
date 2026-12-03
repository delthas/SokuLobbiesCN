"""One shared hostlist and transparent spectator UDP relay for all lobby processes.

Lobby processes publish complete snapshots to loopback UDP/18081. The public
HTTP endpoint keeps the existing /games shape; each started game gets a public
UDP port. Game datagrams are passed through except for spectator-tree
HELLO/REDIRECT addresses used during hole punching.
"""

import argparse
import urllib.request
import hmac
import ipaddress
import json
import os
import re
import selectors
import socket
import struct
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


SNAPSHOT_TTL = 12
VIEWER_TTL = 90
HOST_TTL = 900
MAX_VIEWERS = 64
MAX_TOTAL_VIEWERS = 512
MAX_PACKET = 4096
MAX_ROUTES_PER_GAME = 8
HANDSHAKE_TIMEOUT = 5
IPV6_FALLBACK_DELAY = 2
HELLO_FALLBACK_DELAY = 1.5
# An IPv6Map match can hand the session on more than once before it reaches the
# node that serves it (measured: eight announcements in one probe).
MAX_MAP_HOPS = 6
IPV6MAP_ANNOUNCE = 0x36
IPV6MAP_ANNOUNCE_HOP = 0x05
HOST_GAME = 0x0D
GAME_MATCH = 0x04
GAME_REPLAY_REQUEST = 0x0B
CLIENT_GAME = 0x0E
INIT_REQUEST = 0x05
HELLO = 0x01
OLLEH = 0x03
REDIRECT = 0x08
INIT_SUCCESS = 0x06
INIT_ERROR = 0x07
QUIT = 0x0B
# Probing has exactly one purpose: read the two characters of a match, once.
# They cannot change while the match runs, so a match that has them is never
# probed again, and a match that was probed already is left alone as well - each
# session costs the host (and the public forwarding service in front of it) its
# only spectator slot, which is the slot a real client needs.
# One session at a time: a real client is a single spectator, and the relays the
# matches sit behind see every session as a new peer. Two concurrent sessions
# from this one address made the service look like a swarm of clients and
# disturbed the public forwarding services, which is what the players noticed.
PROBE_WORKERS = 1
# Probes of new matches are spread out so a busy lobby is not hit by a burst.
PROBE_INITIAL_DELAY = 6
PROBE_INITIAL_SPREAD = 18
# A probe that finished the handshake but has no match data yet: the node sends
# GAME_MATCH in response to a GAME_REPLAY_REQUEST, which can take a moment after
# the handshake (measured: some sessions answered INIT_SUCCESS and then needed
# more than two seconds). Occupying the spectator slot during the probe is
# accepted, so this waits long enough to actually receive the match data.
PROBE_MATCH_WAIT = 6.0
# A replay request is answered with GAME_MATCH when a newer match has started and
# with replay data otherwise; one request is enough to learn the match config, so
# the probe repeats it only this often instead of streaming at the game's three
# frames (~50ms) rate, which is needed only to follow the inputs.
WATCH_REQUEST_INTERVAL = 1.0
# One INIT_REQUEST per marker is enough for a live node; a second one covers a
# lost datagram. Once the marker that answered is known, the probe sends at most
# this many further requests and then only listens.
INIT_ANSWERED_SENDS = 2
# Once a node has answered (OLLEH or REDIRECT) it is talking to us, so a slow
# repeat of the request costs the match nothing; a silent node is never repeated
# at all. This is the rate that keeps the handshake alive without flooding.
INIT_ANSWERED_INTERVAL = 1.2
# Hard per-session caps: the redirect chain can bounce between nodes, and each
# bounce used to re-arm the greeting and the INIT rotation, which is what made a
# failing probe send fifty packets. Two redirects is all the protocol's first
# spectator slot needs (the punch is what opens it), and the whole session never
# sends more than this many INIT_REQUESTs.
MAX_REDIRECTS = 2
MAX_INIT_SENDS = 24
# The four known build markers are the probe's backbone: every additional id
# only ever gets a slot after them, so no amount of learned traffic can push
# them out. Confirmed ids come first (a live host accepted them), observed but
# unconfirmed ids are kept as short hints.
# How many build markers one probe may ask for (a real client asks for one).
MAX_MARKER_CANDIDATES = 2
MAX_LEARNED_ACCEPTED = 2
MAX_HINT_GAME_IDS = 4
HINT_ID_WAIT = 0.4
# Remember the marker a host accepted, keyed by the address the lobby reports
# for it: later matches from the same host skip both the rotation and the scan.
HOST_GAME_ID_LIMIT = 1024
HOST_GAME_ID_TTL = 6 * 3600
# The game sends five HELLOs per frame while connecting, but the reference
# spectator implementation sends one burst of five and then waits for OLLEH.
# That is the minimum that still opens a mapping on the peer and on any relay in
# between, so a probe sends at most `HELLO_ATTEMPTS` such bursts, `HELLO_RETRY`
# apart, and nothing after that.
HELLO_BURST = 5
HELLO_BURST_GAP = 0.1
# The doc: after a REDIRECT the client "will simultenously send packets to the
# target", so the burst is re-armed for the target - but only up to this many
# bursts per session, which keeps a bouncing probe bounded.
HELLO_ATTEMPTS = 3
HELLO_RETRY = 2.0
# A host only answers an INIT_REQUEST whose game id matches its build, so each
# known id gets its own window before the probe rotates to the next one.
INIT_RETRY = 0.5
INIT_GAME_ID_WAIT = 1.2
# A host redirects a spectator into its own tree when it has no free child
# slot.  The relay can still reach that child when it is directly reachable, so
# the probe does follow a REDIRECT - but only for as long as this, because a
# child behind NAT never answers and the client itself simply gives up on such
# a match and lets the user pick another one.
REDIRECT_WAIT = 2.5
HIDE_AFTER_FAILURES = 0
# The protocol's hole punching: a redirected spectator asks the peer that
# redirected it to punch the target for it - a HELLO whose peer_address is that
# peer and whose target_address is the redirect target. The peer then sends a
# PUNCH carrying the spectator's address to the target, and the target answers
# OLLEH to the spectator, which is what opens its NAT. Without that step a
# single knock on the target is simply dropped.
PUNCH_REQUEST_REPEAT = 2
PUNCH_REQUEST_GAP = 0.1
# The protocol doc's tree: the host's only child is the client, so a host always
# redirects a spectator to the client, and the first spectator slot lives there.
# The lobby reports that player's own address too, which the redirect may not
# name (it can point at a relay instead), so it is knocked on as well.
CLIENT_GAME_PORT = 10800
PROBE_WAIT = 3.0
# Soku2 hosts answer this player-to-player version query with their version
# (SokuMod/BackgroundHost.cpp); vanilla games never answer it.
SOKU2_VERSION_REQUEST = 0xD3
COUNTRY_RETRY_DELAY = 5
COUNTRY_CACHE_LIMIT = 4096
REGION_LOG_TAIL = 8 * 1024 * 1024
REGION_LOG_POLL = 2
# The client asks this service for the hostlist; the games it cannot see itself
# are forwarded from Konni's public list (the client may not be able to reach it,
# and its entries carry the characters Konni's own relay read).
KONNI_URL = "https://konni.delthas.fr/games"
KONNI_REFRESH = 20.0
KONNI_TIMEOUT = 10.0
GEO_TOOL = "/root/ips/ips"
GEO_DATABASE = "/root/ips/qqwry_251208.dat"
# The lobby monitors already append "<name> <ip> [<region>] … has joined the
# lobby." to connect.log, which gives the region of both players without any
# lobby-server change.
CONNECT_LOG = "/root/connect.log"
IP_REGEX = re.compile(r"(?:\d{1,3}\.){3}\d{1,3}")
# The bundled qqwry database reports regions as "<国家>[–<省>…]", so the
# first dash separated chunk picks the flag key used by the client
# (assets/flags/list.json uses ISO 3166-1 alpha-2 keys).
COUNTRY_BY_REGION = {
    "中国": "cn", "日本": "jp", "韩国": "kr", "朝鲜": "kp", "蒙古": "mn",
    "美国": "us", "加拿大": "ca", "墨西哥": "mx", "巴西": "br", "阿根廷": "ar",
    "智利": "cl", "秘鲁": "pe", "哥伦比亚": "co", "委内瑞拉": "ve",
    "英国": "gb", "法国": "fr", "德国": "de", "意大利": "it", "西班牙": "es",
    "葡萄牙": "pt", "荷兰": "nl", "比利时": "be", "卢森堡": "lu", "瑞士": "ch",
    "奥地利": "at", "瑞典": "se", "挪威": "no", "丹麦": "dk", "芬兰": "fi",
    "冰岛": "is", "爱尔兰": "ie", "波兰": "pl", "捷克": "cz", "匈牙利": "hu",
    "罗马尼亚": "ro", "保加利亚": "bg", "希腊": "gr", "土耳其": "tr", "俄罗斯": "ru",
    "乌克兰": "ua", "白俄罗斯": "by", "塞尔维亚": "rs", "克罗地亚": "hr",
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
COUNTRY_BY_REGION_SPECIAL = (("香港", "hk"), ("台湾", "tw"), ("澳门", "mo"))
CHARACTER_NAMES = (
    "reimu", "marisa", "sakuya", "alice", "patchouli", "youmu", "remilia", "yuyuko", "yukari",
    "suika", "reisen", "aya", "komachi", "iku", "tenshi", "sanae", "cirno", "meiling",
    "utsuho", "suwako",
)
# Every build marker a host can demand in INIT_REQUEST. The 16 bytes are the
# game's own version string (th123.exe 0x858B80, 0x858B90 when SWR is not
# linked); netcode mods rewrite them so that the game's byte-exact version
# check refuses mixed builds:
#   0x6C... Giuroll 0.6, 62fps (the common default)  0x6B... Giuroll 0.6, 60fps
#   0x6E... vanilla           0x46... vanilla, SWR not linked
#   0x64... SokuRoll          0x6F53D529... SokuRoll, SWR not linked
#   0x69... / 0x6A... Giuroll < 0.6
# (Giuroll writes VERSION_BYTE_60/62 into 0x858B80 and into the first byte of
# every spectate INIT_REQUEST; the maintained fork lists the whole alphabet.)
# Giuroll and SokuRoll ids share the vanilla NoRoll suffix, so only the first
# byte differs. Ids outside this table are never guessed for: an unknown mod is
# simply not probed.
NOROLL_ID_SUFFIX = bytes.fromhex("7365D9FFC46E488D7CA19231347295")
SPECTATE_GAME_IDS = (
    bytes([0x6C]) + NOROLL_ID_SUFFIX,                    # Giuroll 0.6, 62fps
    bytes([0x6E]) + NOROLL_ID_SUFFIX,                    # vanilla
    bytes([0x64]) + NOROLL_ID_SUFFIX,                    # SokuRoll
    bytes([0x6B]) + NOROLL_ID_SUFFIX,                    # Giuroll 0.6, 60fps
    bytes.fromhex("46C967C8ACF2444DB8B1ECDED4D5404A"),    # vanilla, no SWR
    bytes.fromhex("6F53D529FAC96018859C21E27136709F"),    # SokuRoll, no SWR
    bytes([0x69]) + NOROLL_ID_SUFFIX,                    # Giuroll < 0.6
    bytes([0x6A]) + NOROLL_ID_SUFFIX,                    # Giuroll < 0.6
)
# The first entries are the ones actually seen in the wild, so they keep the
# full reference window; the rest are legacy/rare and only get a short one.
COMMON_GAME_ID_COUNT = 4
INIT_REQUEST_STUFF = bytes([0x3B, 0xAA, 0x01, 0x6E, 0x28, 0x00, 0xFC, 0x30])
PUT_TOKEN = "a4e9c701d83b4f2695ac7e1d0b38f642"


def authorized_put(header):
    return hmac.compare_digest(header or "", "Bearer " + PUT_TOKEN)


def country_from_region(region):
    """Turn a qqwry region string ("中国–广东–深圳 移动") into a flag key ("cn")."""
    text = region.strip().strip("[]").strip()
    if not text:
        return ""
    for dash in ("—", "－", "－", "-", "–"):
        text = text.replace(dash, "–")
    parts = [part.strip() for part in text.split("–") if part.strip()]
    if not parts:
        return ""
    first = parts[0]
    tail = " ".join(parts[1:]) if len(parts) > 1 else text
    if first.startswith("中国"):
        rest = (first[2:].strip() + " " + tail).strip()
        for name, code in COUNTRY_BY_REGION_SPECIAL:
            if rest.startswith(name):
                return code
        return "cn"
    for name, code in COUNTRY_BY_REGION.items():
        if first.startswith(name):
            return code
    for name, code in COUNTRY_BY_REGION_SPECIAL:
        if first.startswith(name):
            return code
    return ""


def parse_geo_country(output):
    start = output.find("[")
    end = output.rfind("]")
    if start < 0 or end <= start:
        return ""
    return country_from_region(output[start + 1:end])


def parse_match_ids(data):
    """Read the raw match fields out of a HOST_GAME/GAME_MATCH packet.

    Returns (characters, stage) even when the values are outside the vanilla
    range, which is what `parse_game_match` filters out: a host running a
    character mod (Soku2 and friends) reports ids a vanilla client cannot
    resolve, and the client crashes while loading the watch scene.
    """
    if len(data) < 19 or data[0] != HOST_GAME or data[1] != GAME_MATCH:
        return None
    body = data[2:]
    offset = 0
    characters = []
    for _ in range(2):
        if offset + 4 > len(body):
            return None
        characters.append(body[offset])
        deck_size = body[offset + 3]
        offset += 4 + deck_size * 2
        if offset >= len(body):
            return None
        offset += 1
    if offset >= len(body):
        return None
    return characters, body[offset]


def incompatible_match_reason(match_ids):
    """Describe why a match cannot be watched by an unmodified client.

    Only the characters are checked: the vanilla `CharacterPacked` enum has
    twenty entries, so a larger id can only come from a character mod (Soku2
    and friends), whose spectator data makes unmodified clients crash while
    the watch scene loads.  Stage ids are not checked on purpose - vanilla
    Soku uses ids up to 38 (SokuLib/src/Stage.hpp).
    """
    if not match_ids:
        return ""
    characters = match_ids[0]
    if any(character >= len(CHARACTER_NAMES) for character in characters):
        return "modded characters {:d}/{:d}".format(characters[0], characters[1])
    return ""


def parse_game_match(data):
    """Read the two characters out of a HOST_GAME/GAME_MATCH packet.

    The packet is 0x0D 0x04 followed by a packed PlayerMatchData for each
    player (character, skin, deck id, deck size, cards, disabled flag), then
    stage, music, seed and match id.  Packets that do not name both vanilla
    characters (for instance the character select placeholder) yield None.
    """
    match_ids = parse_match_ids(data)
    if not match_ids:
        return None
    characters = match_ids[0]
    if any(character >= len(CHARACTER_NAMES) for character in characters):
        return None
    return CHARACTER_NAMES[characters[0]], CHARACTER_NAMES[characters[1]]


def build_spectate_hello(relay):
    return b"\x01" + sockaddr(relay) + sockaddr(relay) + b"\x00\x00\x00\xbc"


def build_init_request(game_id):
    base = bytes([INIT_REQUEST]) + game_id + INIT_REQUEST_STUFF + bytes([0])
    return base + bytes(65 - len(base))


def build_replay_request(frame_id, match_id=0):
    return bytes([CLIENT_GAME, GAME_REPLAY_REQUEST]) + struct.pack("<I", frame_id) + bytes([match_id])



def ipv6map_endpoint(data):
    """Parse an IPv6Map hand-off announcement.

    Hosts behind IPv6Map answer a spectator INIT_REQUEST with a 0x36/0x05
    packet carrying the IPv6 endpoint that actually serves the session
    ("6" + 0x05 + flags + 16-byte address + port).  Connecting to the
    snapshot address never completes the handshake, so the relay has to
    follow the announced endpoint instead of forwarding the packet.
    """
    if len(data) < 24 or data[0] != IPV6MAP_ANNOUNCE or data[1] != IPV6MAP_ANNOUNCE_HOP:
        return None
    try:
        address = str(ipaddress.IPv6Address(data[6:22]))
        port = int.from_bytes(data[22:24], "big")
    except (ValueError, TypeError):
        return None
    if not 1 <= port <= 65535:
        return None
    return address, port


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
    for offset in (1, 17):
        address = parse_sockaddr(result[offset:offset + 16])
        if address in routes:
            target = routes[address]
            result[offset + 2:offset + 4] = target[1].to_bytes(2, "big")
            result[offset + 4:offset + 8] = socket.inet_aton(target[0])
    return bytes(result)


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


def open_upstream(target):
    upstream = socket.socket(target[0], socket.SOCK_DGRAM)
    upstream.setblocking(False)
    return upstream


class Hub:
    def __init__(self, bind, public_ip, http_port, control_port, first_port, last_port,
                 allow_private_targets=False, probe=True, probe_only=None,
                 konni_url=KONNI_URL, konni_only=False,
                 debug_viewer=None, debug_all=False,
                 geo_tool=GEO_TOOL, geo_database=GEO_DATABASE, connect_log=CONNECT_LOG):
        self.bind = bind
        self.public_ip = public_ip
        self.http_port = http_port
        self.control_port = control_port
        self.ports = range(first_port, last_port + 1)
        self.allow_private_targets = allow_private_targets
        self.probe_enabled = probe
        # Testing filter: when set, only matches whose host or client name
        # contains one of these names are probed. Everything else is still
        # listed and still watchable; it simply keeps its characters unknown.
        self.probe_only = [name.lower() for name in (probe_only or []) if name]
        # Games forwarded from Konni's public list, refreshed in the background.
        # `konni_only` stops this relay from publishing anything of its own: no
        # started-match entries, no relay ports, no probes - the service then only
        # forwards that public list to clients that cannot reach it.
        self.konni_only = konni_only
        self.konni_url = konni_url
        self.konni_games = []
        self.konni_error = ""
        self.konni_last = 0.0
        self.debug_viewer = debug_viewer
        self.debug_all = debug_all
        self.geo_tool = geo_tool
        self.geo_database = geo_database
        self.geo_enabled = bool(geo_tool) and os.path.exists(geo_tool)
        self.connect_log = connect_log if (connect_log and os.path.exists(connect_log)) else ""
        self.countries = {}
        self.player_countries = {}
        self.player_ips = {}
        self.region_pending = ""
        self.selector = selectors.DefaultSelector()
        self.lock = threading.RLock()
        self.snapshots = {}
        self.games = {}
        self.hosts = {}
        self.last_put = {}
        self.probe_inflight = set()
        # The game id also depends on the local unlock/patch state. Keep the
        # known vanilla/SokuRoll ids as the backbone of every probe, then keep
        # confirmed ids and a few unconfirmed hints observed from real
        # spectator clients passing through this relay.
        self.spectate_game_ids = list(SPECTATE_GAME_IDS)
        self.hint_game_ids = []
        self.host_game_ids = {}
        self.control = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.control.bind(("127.0.0.1", control_port))
        self.control.setblocking(False)
        self.selector.register(self.control, selectors.EVENT_READ, ("control", None))

    def resolve_country(self, address):
        """Look the address up in the bundled region database (cached)."""
        if not address:
            return ""
        with self.lock:
            if address in self.countries:
                return self.countries[address]
        code = ""
        if self.geo_enabled:
            try:
                ip = ipaddress.ip_address(address)
            except ValueError:
                ip = None
            if ip is not None and ip.version == 4 and ip.is_global:
                try:
                    result = subprocess.run(
                        [self.geo_tool, "--file", self.geo_database, address],
                        timeout=4, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                    code = parse_geo_country(result.stdout.decode("utf-8", "replace"))
                except (OSError, subprocess.SubprocessError):
                    code = ""
        with self.lock:
            if len(self.countries) >= COUNTRY_CACHE_LIMIT:
                self.countries.clear()
            self.countries[address] = code
        return code

    def consume_region_line(self, line):
        """Record name -> ip/country from one connect.log join line."""
        if " has joined the lobby." not in line:
            return
        body = re.sub(r"^(?:\d+:)?\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},", "", line)
        matches = list(IP_REGEX.finditer(body))
        if not matches:
            return
        name = body[:matches[0].start()].strip()
        if not name:
            # Relayed connections are named after their relay address
            # ("8.134.214.80_45388 223.73.177.125 (…) has joined the lobby."),
            # so the first token is the name even though it starts with an IP.
            name = body.split(" ", 1)[0].strip()
        if not name:
            return
        # The last address is the player's own one; the first can be a relay.
        address = matches[-1].group()
        tail = body[matches[-1].end():]
        country = ""
        region = re.match(r"^\s+\[([^\]]*)\]", tail)
        if region:
            country = country_from_region(region.group(1))
        with self.lock:
            self.player_ips[name] = address
            if country:
                self.player_countries[name] = country

    def consume_region_chunk(self, chunk):
        text = self.region_pending + chunk
        lines = text.split("\n")
        self.region_pending = lines.pop()
        for line in lines:
            self.consume_region_line(line)

    def region_log_loop(self):
        if not self.connect_log:
            return
        try:
            offset = max(0, os.path.getsize(self.connect_log) - REGION_LOG_TAIL)
        except OSError:
            return
        while True:
            time.sleep(REGION_LOG_POLL)
            try:
                size = os.path.getsize(self.connect_log)
                if size < offset:
                    # Log rotated or truncated: start over.
                    offset = 0
                    self.region_pending = ""
                    with self.lock:
                        self.player_countries.clear()
                        self.player_ips.clear()
                if size <= offset:
                    continue
                with open(self.connect_log, "r", encoding="utf-8", errors="replace") as handle:
                    handle.seek(offset)
                    chunk = handle.read(4 << 20)
                    offset = handle.tell()
                self.consume_region_chunk(chunk)
            except OSError:
                continue

    def country_loop(self):
        while True:
            time.sleep(COUNTRY_RETRY_DELAY)
            pending = []
            with self.lock:
                for key, game in self.games.items():
                    # The lobby logs carry the players' own addresses, so their
                    # regions are more accurate than the advertised game
                    # address (which is often an IPv6Map/swarm relay).
                    host_code = self.player_countries.get(game.get("host_name", ""), "")
                    client_code = self.player_countries.get(game.get("client_name", ""), "")
                    if host_code and game.get("host_country") != host_code:
                        game["host_country"] = host_code
                    if client_code and game.get("client_country") != client_code:
                        game["client_country"] = client_code
                    if self.geo_enabled:
                        if not game.get("host_country") and game.get("host_ip"):
                            pending.append((key, "host_country", game["host_ip"]))
                        if not game.get("client_country") and game.get("client_ip"):
                            pending.append((key, "client_country", game["client_ip"]))
            for key, field, address in pending:
                code = self.resolve_country(address)
                if code:
                    with self.lock:
                        game = self.games.get(key)
                        if game and not game.get(field):
                            game[field] = code


    def close_game(self, key):
        game = self.games.pop(key, None)
        if not game:
            return
        for viewer in game["viewers"].values():
            self.close_viewer(viewer)
        for route in game["routes"].values():
            self.selector.unregister(route["listener"])
            route["listener"].close()

    def close_viewer(self, viewer):
        for upstream in viewer["upstreams"].values():
            self.selector.unregister(upstream)
            upstream.close()

    def tracing(self, address):
        """Whether this viewer's packets should be logged (--debug-viewer/--debug-all)."""
        return self.debug_all or self.debug_viewer == address[0]

    def upstream_for(self, key, address, viewer, target):
        family = target[0]
        upstream = viewer["upstreams"].get(family)
        if upstream is None:
            upstream = open_upstream(target)
            viewer["upstreams"][family] = upstream
            self.selector.register(upstream, selectors.EVENT_READ,
                                   ("upstream", key, address, family))
        return upstream

    def switch_ipv6map_target(self, key, address, viewer, route, endpoint):
        """Re-point one viewer's route at an announced IPv6Map endpoint."""
        target = make_target(endpoint[0], endpoint[1])
        current = viewer["actual_targets"].get(route["port"], route["target"])
        if target_endpoint(current) == target_endpoint(target):
            return False
        if viewer["map_hops"] >= MAX_MAP_HOPS:
            return False
        packet = viewer["last_init"] or viewer["last_hello"]
        if not packet:
            return False
        viewer["map_hops"] += 1
        viewer["map_switched"] = True
        viewer["actual_targets"][route["port"]] = target
        try:
            upstream = self.upstream_for(key, address, viewer, target)
            for replay in (viewer["last_hello"], viewer["last_init"]):
                if replay:
                    upstream.sendto(replay, target_sockaddr(target))
        except OSError:
            return False
        return True

    def close_child_routes(self, game):
        for port, route in list(game["routes"].items()):
            if port == game["port"]:
                continue
            self.selector.unregister(route["listener"])
            route["listener"].close()
            del game["routes"][port]

    def add_route(self, key, target):
        game = self.games[key]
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

    def sync_games(self, now):
        if self.konni_only:
            for key in list(self.games):
                self.close_game(key)
            return
        wanted = {}
        for lobby, (instance, timestamp, entries) in list(self.snapshots.items()):
            if now - timestamp > SNAPSHOT_TTL:
                del self.snapshots[lobby]
                continue
            for entry in entries:
                try:
                    ipv4_target = None
                    try:
                        ipv4 = ipaddress.IPv4Address(entry["host"])
                        port = int(entry["port"])
                        if (ipv4.is_global or self.allow_private_targets) and 1 <= port <= 65535:
                            ipv4_target = make_target(str(ipv4), port)
                    except (KeyError, ValueError, TypeError):
                        pass
                    # The Soku spectator HELLO packet embeds two sockaddr_in
                    # structures.  They cannot describe an IPv6 endpoint, so
                    # the reported IPv4 endpoint is preferred whenever it
                    # exists.  The IPv6 endpoint the lobby announced is kept as
                    # the fallback: an IPv4 node that has no free spectator
                    # slot redirects into a tree the relay cannot reach, while
                    # the same match often answers directly over IPv6.
                    ipv6_target = None
                    if entry.get("ipv6") and entry.get("port6"):
                        try:
                            ipv6 = ipaddress.IPv6Address(entry["ipv6"])
                            port6 = int(entry["port6"])
                            if (ipv6.is_global or self.allow_private_targets) and 1 <= port6 <= 65535:
                                ipv6_target = make_target(str(ipv6), port6)
                        except (KeyError, ValueError, TypeError):
                            pass
                    target = ipv4_target or ipv6_target
                    if target is None:
                        continue
                    fallback = ipv6_target if (ipv4_target and ipv6_target) else None
                    key = (lobby, instance, int(entry["machine"]), int(entry["generation"]))
                    game_id = None
                    if entry.get("game_id"):
                        try:
                            candidate = bytes.fromhex(str(entry["game_id"]))
                            if len(candidate) == 16 and candidate != bytes(16):
                                game_id = candidate
                        except ValueError:
                            pass
                    # host_ip/client_ip are the players' lobby connection
                    # addresses, which is what the region database knows; the
                    # advertised "host" address is only a fallback because it
                    # can be a relay (IPv6Map/swarm).
                    wanted[key] = (target, fallback,
                                   str(entry["host_name"])[:80], str(entry["client_name"])[:80],
                                   str(entry.get("host_ip") or entry.get("host") or ""),
                                   str(entry.get("client_ip") or ""), game_id)
                except (KeyError, ValueError, TypeError):
                    continue
        # The same match can be announced by more than one lobby snapshot (two
        # lobbies, or a lobby whose instance changed): keep one entry per match,
        # otherwise the client sees the same players on several relay ports.
        seen_targets = {}
        for key in sorted(wanted):
            target, fallback, host_name, client_name, host_ip, client_ip, game_id = wanted[key]
            seen_targets[(target_endpoint(target), host_name, client_name)] = key
        if len(seen_targets) != len(wanted):
            wanted = {key: value for key, value in wanted.items() if key in set(seen_targets.values())}
        # One relay port per room, not per battle: a new battle in the same room
        # takes the port over, so a client that is watching never sees the match
        # move to another port.
        by_room = {}
        for key in self.games:
            by_room.setdefault(key[:3], []).append(key)
        for key in list(self.games):
            if key not in wanted:
                if any(other[:3] == key[:3] for other in wanted):
                    continue            # a newer battle inherits its relay port
                self.close_game(key)
        used = {route["port"] for game in self.games.values() for route in game["routes"].values()}
        for key, (target, fallback, host_name, client_name, host_ip, client_ip, game_id) in wanted.items():
            self.hosts.pop(target_endpoint(target), None)
            if key in self.games:
                game = self.games[key]
                if game["target"] != target:
                    for viewer in game["viewers"].values():
                        self.close_viewer(viewer)
                    game["viewers"].clear()
                    self.close_child_routes(game)
                game.update(target=target, fallback=fallback,
                            host_name=host_name, client_name=client_name,
                            host_ip=host_ip, client_ip=client_ip, game_id=game_id)
                game["routes"][game["port"]]["target"] = target
                continue
            previous = next((other for other in by_room.get(key[:3], ()) if other in self.games), None)
            if previous is not None:
                game = self.games.pop(previous)
                port = game["port"]
                listener = game["listener"]
                for viewer in game["viewers"].values():
                    self.close_viewer(viewer)
                game["viewers"].clear()
                self.close_child_routes(game)
                game.update(target=target, fallback=fallback, host_name=host_name,
                            client_name=client_name, host_ip=host_ip, client_ip=client_ip,
                            game_id=game_id, probe_attempts=0, probe_done=False,
                            probe_after=now + PROBE_INITIAL_DELAY + port % PROBE_INITIAL_SPREAD,
                            probe_failures=0, incompatible="", verified=False)
                game["routes"] = {port: dict(port=port, listener=listener, target=target,
                                             last=time.monotonic())}
                self.games[key] = game
                by_room.setdefault(key[:3], []).append(key)
                try:
                    self.selector.unregister(listener)
                except KeyError:
                    pass
                self.selector.register(listener, selectors.EVENT_READ, ("listener", key, port))
                used.add(port)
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
                game = dict(port=relay_port, listener=listener, target=target, fallback=fallback,
                            host_name=host_name, client_name=client_name, viewers={},
                            spectatable=True, host_character="", client_character="",
                            host_country="", client_country="",
                            host_ip=host_ip, client_ip=client_ip, game_id=game_id,
                            probe_attempts=0, probe_done=False,
                            probe_after=now + PROBE_INITIAL_DELAY + relay_port % PROBE_INITIAL_SPREAD,
                            probe_failures=0, incompatible="", verified=False,
                            routes={relay_port: root_route})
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
        data, address = route["listener"].recvfrom(MAX_PACKET + 1)
        if len(data) > MAX_PACKET or not data:
            return
        now = time.monotonic()
        viewer = game["viewers"].get(address)
        if viewer is None:
            if len(game["viewers"]) >= MAX_VIEWERS or sum(
                len(item["viewers"]) for item in self.games.values()
            ) >= MAX_TOTAL_VIEWERS:
                return
            viewer = dict(upstreams={}, last=now, actual_targets={},
                          pending_route=None, last_sent_route=route_port,
                          handshake_started=None, spectator_ready=False,
                          last_init=None, first_hello=None, last_hello=None,
                          root_hello_response=False, fallback_target=None,
                          client_node_tried=False,
                          root_progress=False, map_hops=0, map_switched=False)
            game["viewers"][address] = viewer
        viewer["last"] = now
        viewer["last_sent_route"] = route_port
        route["last"] = now
        if route_port == game["port"] and data[0] == 1 and len(data) == 37:
            if viewer["first_hello"] is None:
                viewer["first_hello"] = now
            viewer["last_hello"] = data
        if data[0] == 5 and len(data) >= 65:
            if viewer["handshake_started"] is None:
                viewer["handshake_started"] = now
            if route_port == game["port"]:
                viewer["last_init"] = data
                viewer["last_game_id"] = data[1:17]
                # 127.0.0.1 is this service's own active probe: only ids
                # supplied by actual remote clients are learned.
                if address[0] != "127.0.0.1":
                    self.learn_game_id(data[1:17])
                    if viewer.get("logged_marker") != data[1:17]:
                        viewer["logged_marker"] = data[1:17]
                        print("Spectator hub: client {}:{} asks to watch {} vs {} "
                              "with build marker {}".format(
                                  address[0], address[1], game["host_name"],
                                  game["client_name"], data[1:17][:1].hex()), flush=True)
        try:
            routes = {
                (self.public_ip, port): target_endpoint(viewer["actual_targets"].get(port, item["target"]))
                for port, item in game["routes"].items()
                if viewer["actual_targets"].get(port, item["target"])[0] == socket.AF_INET
            }
            fallback = viewer.get("fallback_target")
            original = data
            data = rewrite_hello_routes(data, routes)
            target = viewer["actual_targets"].get(route_port, route["target"])
            upstream = self.upstream_for(key, address, viewer, target)
            sent = upstream.sendto(data, target_sockaddr(target))
            if fallback:
                # Mirror the packet to the announced IPv6 endpoint without
                # giving up the path above; whichever answers first wins.
                try:
                    self.upstream_for(key, address, viewer, fallback).sendto(
                        original, target_sockaddr(fallback))
                except OSError:
                    pass
            if self.tracing(address) and data[0] != 1:
                source = upstream.getsockname()
                print("DEBUG viewer {}:{} route {} -> {}:{} from {}:{} opcode {} length {} sent {}".format(
                    address[0], address[1], route_port, target[1], target[2],
                    source[0], source[1], data[0], len(data), sent), flush=True)
            if data[0] == QUIT:
                # A probe is deliberately short-lived. Keeping its upstream
                # sockets around until VIEWER_TTL makes the real host retain
                # several dead spectators and continue greeting them; repeated
                # probes then fill the spectator tree and interfere with each
                # other. QUIT has already reached the selected endpoint, so
                # the relay state can be released immediately.
                self.close_viewer(viewer)
                game["viewers"].pop(address, None)
        except OSError as error:
            if self.tracing(address):
                print("DEBUG viewer send error {}:{} {}".format(
                    address[0], address[1], error), flush=True)

    @staticmethod
    def route_for_source(game, viewer, source, opcode):
        # Prefer the exact endpoint learned from the child's punch response.
        fallback = viewer.get("fallback_target")
        if fallback and target_endpoint(fallback) == source_endpoint(source):
            return game["routes"].get(game["port"])
        for port, route in game["routes"].items():
            if target_endpoint(viewer["actual_targets"].get(port, route["target"])) == source_endpoint(source):
                return route
        pending = game["routes"].get(viewer["pending_route"])
        if opcode == 3 and pending and source[0] == pending["target"][1]:
            return pending
        matching = [route for port, route in game["routes"].items()
                    if (route["target"][1] == source[0] or
                        viewer["actual_targets"].get(port, route["target"])[1] == source[0])]
        if len(matching) == 1:
            return matching[0]
        return game["routes"].get(viewer["last_sent_route"]) if any(
            route["port"] == viewer["last_sent_route"] for route in matching) else None

    def learn_game_id(self, game_id, accepted=False):
        """Remember a game id observed from a real spectator client.

        The four known ids are never dropped: they are the only candidates that
        do not depend on traffic this service cannot verify, and a hostile (or
        merely modded) client sending garbage ids must not be able to push them
        out of the probe window. An id a live host answered is put in front of
        them; an unconfirmed id is only kept as a short hint.
        """
        if (not isinstance(game_id, bytes) or len(game_id) != 16 or
                game_id == bytes(16)):
            return
        if not accepted:
            if game_id in self.spectate_game_ids or game_id in self.hint_game_ids:
                return
            self.hint_game_ids.insert(0, game_id)
            del self.hint_game_ids[MAX_HINT_GAME_IDS:]
            return
        if game_id in self.spectate_game_ids:
            self.spectate_game_ids.remove(game_id)
        self.hint_game_ids = [item for item in self.hint_game_ids if item != game_id]
        self.spectate_game_ids.insert(0, game_id)
        confirmed = [item for item in self.spectate_game_ids if item not in SPECTATE_GAME_IDS]
        del confirmed[MAX_LEARNED_ACCEPTED:]
        self.spectate_game_ids = confirmed + [seed for seed in SPECTATE_GAME_IDS]
        print("Spectator hub: host accepted game id {}".format(game_id.hex()), flush=True)

    def remember_host_game_id(self, host_key, game_id):
        """Keep the marker a host accepted, so its next match needs no rotation."""
        if not host_key or not isinstance(game_id, bytes) or len(game_id) != 16:
            return
        with self.lock:
            self.host_game_ids[host_key] = (game_id, time.monotonic())
            if len(self.host_game_ids) > HOST_GAME_ID_LIMIT:
                stale = sorted(self.host_game_ids.items(), key=lambda item: item[1][1])
                for key, _ in stale[:len(self.host_game_ids) - HOST_GAME_ID_LIMIT]:
                    del self.host_game_ids[key]

    def host_game_id(self, host_key):
        """The marker this host answered to recently, if any."""
        if not host_key:
            return None
        with self.lock:
            entry = self.host_game_ids.get(host_key)
        if not entry or time.monotonic() - entry[1] >= HOST_GAME_ID_TTL:
            return None
        return entry[0]

    def receive_upstream(self, key, address, family=None):
        game = self.games.get(key)
        viewer = game and game["viewers"].get(address)
        if not viewer:
            return
        try:
            if family is None:
                family = game["target"][0]
            data, source = viewer["upstreams"][family].recvfrom(MAX_PACKET + 1)
            if not 0 < len(data) <= MAX_PACKET:
                return
            route = self.route_for_source(game, viewer, source, data[0])
            if self.tracing(address):
                subtype = " sub {}".format(data[1]) if data[0] in (HOST_GAME, CLIENT_GAME) and len(data) > 1 else ""
                print("DEBUG upstream {}:{} opcode {} length {} route {}{}".format(
                    source[0], source[1], data[0], len(data),
                    route["port"] if route else "dropped", subtype), flush=True)
            if not route:
                return
            endpoint = ipv6map_endpoint(data)
            if endpoint and self.switch_ipv6map_target(key, address, viewer, route, endpoint):
                # The IPv6Map announcement is consumed by the relay: the
                # session continues against the announced endpoint, so the
                # viewer keeps talking to this relay port as usual.
                viewer["last"] = time.monotonic()
                return
            # Answers are relayed unchanged, whether they come from the match's
            # own node or from the announced IPv6 endpoint tried next to it.
            if route["port"] == game["port"]:
                viewer["root_hello_response"] = True
            if route["port"] == game["port"] and data[0] in (6, 8):
                viewer["root_progress"] = True
            if data[0] == INIT_SUCCESS and not game.get("incompatible"):
                # A real spectator got through, so this game is connectable
                # even if the probes have been failing.
                game["probe_failures"] = 0
                game["verified"] = True
                accepted_id = viewer.get("last_game_id")
                if accepted_id:
                    game["game_id"] = accepted_id
                    if address[0] != "127.0.0.1":
                        self.learn_game_id(accepted_id, accepted=True)
                if not game["spectatable"]:
                    game["spectatable"] = True
                    print("Spectator hub: {} vs {} is connectable again".format(
                        game["host_name"], game["client_name"]), flush=True)
            if data[0] == HOST_GAME and len(data) > 3 and data[1] == GAME_MATCH:
                # A spectator session already carries the match setup, so the
                # hostlist characters can be filled without any extra probe.
                # A match that names modded characters must not come back: an
                # unmodified client crashes while it loads the watch scene.
                reason = incompatible_match_reason(parse_match_ids(data))
                if reason:
                    self.record_probe_result(key, None, False, reason)
                else:
                    characters = parse_game_match(data)
                    if characters:
                        game["host_character"], game["client_character"] = characters
                        game["probe_done"] = True
            if data[0] == 8 and len(data) == 69:
                # The node in front of the match has no free spectator slot and
                # redirects the viewer to its child. Pass the redirect through
                # (the relay rewrote the child address to one of its own ports):
                # that is the path a real client follows, and the one that works
                # through the public forwarding services most matches sit behind.
                target = parse_sockaddr(data[5:21])
                if target:
                    host = ipaddress.IPv4Address(target[0])
                    if (host.is_global or self.allow_private_targets) and target[1]:
                        child = self.add_route(key, make_target(*target))
                        if child:
                            viewer["pending_route"] = child["port"]
                            rewritten = bytearray(data)
                            rewritten[7:9] = child["port"].to_bytes(2, "big")
                            rewritten[9:13] = socket.inet_aton(self.public_ip)
                            data = bytes(rewritten)
                # the redirect names the client node; knock on the address the
                # lobby reported for that same player as well
                self.knock_client_node(key, address, viewer, target)
            elif data[0] == 3 and viewer["pending_route"] == route["port"]:
                # A punch can make the child answer from a different UDP port
                # than the one carried in REDIRECT. Keep this endpoint for the
                # rest of this viewer's session.
                viewer["actual_targets"][route["port"]] = make_target(*source_endpoint(source))
                viewer["pending_route"] = None
            elif data[0] == 6 and viewer["handshake_started"] is not None:
                viewer["spectator_ready"] = True
            route["listener"].sendto(data, address)
            viewer["last"] = route["last"] = time.monotonic()
        except OSError:
            pass

    def knock_client_node(self, key, address, viewer, redirect_target):
        """Also greet the client player's own address, which the lobby reported.

        Only the client node has a spectator slot (the host's only child is the
        client), and a redirect commonly names a relay in front of it. This is
        an extra attempt next to the redirected path, never a replacement, and
        it happens once per viewer.
        """
        game = self.games.get(key)
        if not game or viewer.get("client_node_tried"):
            return False
        client_ip = game.get("client_ip")
        if not client_ip:
            return False
        try:
            endpoint = make_target(client_ip, CLIENT_GAME_PORT)
        except ValueError:
            return False
        if redirect_target and target_endpoint(endpoint) == (redirect_target[0], redirect_target[1]):
            return False                      # the redirect already named it
        viewer["client_node_tried"] = True
        route = self.add_route(key, endpoint)
        if not route:
            return False
        try:
            upstream = self.upstream_for(key, address, viewer, endpoint)
            for packet in (viewer["last_hello"], viewer["last_init"]):
                if packet:
                    upstream.sendto(packet, target_sockaddr(endpoint))
        except OSError:
            return False
        print("Spectator hub: {} vs {} redirected; also greeting the client node {}:{}".format(
            game["host_name"], game["client_name"], endpoint[1], endpoint[2]), flush=True)
        return True

    def use_fallback(self, key, address, viewer):
        """Also try the IPv6 endpoint the lobby announced for this match.

        Only used when the session's current path stayed completely silent
        (`cleanup` guards that), and it never replaces that path: the viewer
        keeps talking to the same target as before, and whichever side answers
        first is the one whose answers are relayed. Re-pointing the session here
        used to break matches that sit behind a public forwarding service, which
        only answers over IPv4.
        """
        game = self.games.get(key)
        if not game or not game.get("fallback") or viewer.get("fallback_target"):
            return False
        target = game["fallback"]
        viewer["fallback_target"] = target
        print("Spectator hub: {} vs {} is silent; also trying the announced IPv6 endpoint {}:{}".format(
            game["host_name"], game["client_name"], target[1], target[2]), flush=True)
        try:
            upstream = self.upstream_for(key, address, viewer, target)
            for packet in (viewer["last_hello"], viewer["last_init"]):
                if packet:
                    upstream.sendto(packet, target_sockaddr(target))
        except OSError:
            return False
        return True

    def cleanup(self, now):
        self.sync_games(now)
        for key, game in self.games.items():
            for address, viewer in list(game["viewers"].items()):
                hello_timed_out = (viewer["first_hello"] is not None and
                                   not viewer["root_hello_response"] and
                                   now - viewer["first_hello"] >= HELLO_FALLBACK_DELAY)
                init_timed_out = (viewer["last_init"] is not None and
                                  not viewer["root_progress"] and
                                  viewer["handshake_started"] is not None and
                                  now - viewer["handshake_started"] >= IPV6_FALLBACK_DELAY)
                if game["fallback"] and not viewer.get("fallback_target") and (hello_timed_out or init_timed_out):
                    self.use_fallback(key, address, viewer)
                if now - viewer["last"] > VIEWER_TTL:
                    self.close_viewer(viewer)
                    del game["viewers"][address]
            referenced = {viewer["last_sent_route"] for viewer in game["viewers"].values()}
            referenced.update(viewer["pending_route"] for viewer in game["viewers"].values())
            referenced.update(port for viewer in game["viewers"].values()
                              for port in viewer["actual_targets"])
            for port, route in list(game["routes"].items()):
                if port != game["port"] and port not in referenced and now - route["last"] > VIEWER_TTL:
                    self.selector.unregister(route["listener"])
                    route["listener"].close()
                    del game["routes"][port]
        for key, entry in list(self.hosts.items()):
            if now - entry["last"] > HOST_TTL:
                del self.hosts[key]

    def probe_characters(self, relay_port, preferred_game_id=None, host_key=None, trace=None,
                         accepted=None):
        """Open a throwaway spectator session and read only the match setup.

        `trace`, when given, collects the opcode of every packet the session
        receives, and `accepted`, when given, collects the build marker the host
        answered to; both are only meant for diagnosing a match.

        The host pushes HOST_GAME/GAME_MATCH (which carries both characters)
        as soon as a spectator finishes the handshake, so the probe can quit
        right after parsing it instead of watching the match.

        The flow follows the reference spectator implementation
        (th123-replay-recorder): the host only answers an INIT_REQUEST whose
        16-byte game id matches its own build, so every known id is tried in
        turn; the host's own HELLO is answered with OLLEH like a real client
        does; a REDIRECT is followed because the relay rewrote the child
        address to one of its own ports, while the root route keeps being
        greeted so the relay can move the session to the IPv6 endpoint the
        lobby announced for the same match.

        Candidate order is the four known ids first (a confirmed id and a host
        hint only reorder them), then a short pass over ids seen from real
        clients, and finally - on the first probe of a match the lobby could
        not identify - one bounded scan over every possible Giuroll marker
        byte.

        Returns (characters, reachable, incompatibility): the last value is a
        reason string when the host turns out to run a character mod.
        """
        hello = build_spectate_hello((self.public_ip, relay_port))
        # the two sockaddrs the relay rewrites to the peer and to the redirect
        # target, i.e. the documented punch request
        punch_request = None
        soku2_request = bytes([SOKU2_VERSION_REQUEST, 0, 0, 0])
        root = ("127.0.0.1", relay_port)
        target = root
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(0.2)
        state = "hello"
        game_id_index = 0
        id_started = 0.0
        id_answered = False
        init_sends = 0
        last_hello = 0.0
        last_send = 0.0
        last_version = 0.0
        version_requests = 0
        watch_started = None
        hello_bursts = 0
        init_total = 0
        redirects = 0
        frame = 0
        characters = None
        reachable = False
        incompatible = ""
        with self.lock:
            accepted_ids = list(self.spectate_game_ids)
            hint_ids = list(self.hint_game_ids)
        if preferred_game_id:
            if preferred_game_id in accepted_ids:
                accepted_ids.remove(preferred_game_id)
            accepted_ids.insert(0, preferred_game_id)
        # Ids that are actually seen in the wild keep a full window each; a
        # legacy/rare id and a hinted id only get a short one. `plan` entries
        # are (game_id, window, sends, fast): the flag only drives the socket
        # timeout, so a fast phase does not sleep through its own window.
        common = list(SPECTATE_GAME_IDS[:COMMON_GAME_ID_COUNT])
        if preferred_game_id:
            common = [preferred_game_id] + [item for item in common if item != preferred_game_id]
        # A real client sends ONE game id; the relay in front of the match sees
        # every extra candidate as another peer. So a probe asks at most two
        # markers (the one this host is known to accept first), two requests
        # each like the reference implementation, and never the legacy ones.
        plan = [(game_id, INIT_GAME_ID_WAIT, 2, False) for game_id in common[:MAX_MARKER_CANDIDATES]]
        deadline = time.monotonic() + PROBE_WAIT + 2 + sum(
            wait for _, wait, _, _ in plan)
        redirect_deadline = 0.0
        try:
            while not incompatible and time.monotonic() < deadline:
                now = time.monotonic()
                if redirect_deadline and state == "hello" and now > redirect_deadline:
                    # The redirect target never greeted us: give up on this
                    # match quickly instead of spending the whole window.
                    break
                if state == "hello" and now - last_hello >= HELLO_RETRY:
                    if hello_bursts < HELLO_ATTEMPTS:
                        # A burst like the reference implementation sends: enough
                        # to open the peer's (and the target's) mapping, then
                        # silence.
                        hello_bursts += 1
                        for index in range(HELLO_BURST):
                            sock.sendto(hello, target)
                            if target != root:
                                # keep greeting the root route: the relay can move
                                # this session to the match's IPv6 endpoint there
                                sock.sendto(hello, root)
                            if index + 1 < HELLO_BURST:
                                time.sleep(HELLO_BURST_GAP)
                    # nothing more to send: keep listening until the deadline
                    last_hello = time.monotonic()
                elif state == "init":
                    # A host whose build does not match this game id stays
                    # silent, so rotate through the known ids - but only while
                    # it is silent: once it answered (INIT_SUCCESS or a
                    # REDIRECT) the session belongs to that id and switching
                    # would look like a different spectator joining. Each id is
                    # asked twice at most, like the reference client.
                    send_limit = plan[game_id_index][2] if not id_answered else MAX_INIT_SENDS
                    candidate_wait = plan[game_id_index][1]
                    fast = plan[game_id_index][3]
                    send_interval = (0.0 if fast else INIT_RETRY) if not id_answered \
                        else INIT_ANSWERED_INTERVAL
                    if (init_sends >= send_limit and not id_answered and
                            now - id_started >= candidate_wait):
                        game_id_index += 1
                        if game_id_index >= len(plan):
                            break
                        id_started = now
                        last_send = 0.0
                        init_sends = 0
                        continue
                    if init_total >= MAX_INIT_SENDS:
                        # enough knocking for one probe; the rest of the window
                        # is spent listening only
                        break
                    if (init_sends < send_limit or id_answered) and now - last_send >= send_interval:
                        packet = build_init_request(plan[game_id_index][0])
                        sock.sendto(packet, target)
                        if target != root:
                            sock.sendto(packet, root)
                        init_sends += 1
                        init_total += 1
                        last_send = now
                elif state == "watch":
                    # Ask twice at most: a vanilla host ignores the packet, and
                    # the match data check still catches a modded host later.
                    if watch_started is None:
                        watch_started = now
                    if version_requests < 2 and now - last_version >= 1.0:
                        sock.sendto(soku2_request, target)
                        last_version = now
                        version_requests += 1
                    if characters is not None:
                        break
                    if now - watch_started >= PROBE_MATCH_WAIT:
                        # The handshake worked but the match data is not there
                        # yet (character select). Quit now: the session holds
                        # the host's only spectator slot, and a real client
                        # trying to open this match must not be pushed out.
                        break
                    if now - last_send >= WATCH_REQUEST_INTERVAL:
                        # GAME_MATCH is the answer to a replay request when a
                        # newer match has started; one request is enough for the
                        # config, so this is not the game's streaming rate
                        packet = build_replay_request(frame)
                        sock.sendto(packet, target)
                        if target != root:
                            sock.sendto(packet, root)
                        frame = (frame + 2) & 0xFFFF
                        last_send = now
                try:
                    sock.settimeout(0.005 if (
                        state == "init" and plan[game_id_index][3]
                    ) else 0.2)
                    data, source = sock.recvfrom(MAX_PACKET + 1)
                except socket.timeout:
                    continue
                if not data:
                    continue
                if trace is not None:
                    trace.append(data[0])
                if data[0] == SOKU2_VERSION_REQUEST and len(data) >= 4:
                    incompatible = "Soku2 version {:d}.{:d}{}".format(
                        data[1], data[2], chr(data[3]) if data[3] else "")
                elif data[0] == HELLO:
                    # The host greets the spectator as well and keeps asking
                    # until it is answered.
                    sock.sendto(bytes([OLLEH]), source)
                    if state == "hello":
                        state = "init"
                        last_send = 0.0
                        id_started = now
                        init_sends = 0
                        redirect_deadline = 0.0
                elif data[0] == OLLEH and state == "hello":
                    state = "init"
                    last_send = 0.0
                    id_started = now
                    init_sends = 0
                    redirect_deadline = 0.0
                elif data[0] == REDIRECT and len(data) == 69:
                    redirects += 1
                    if redirects > MAX_REDIRECTS:
                        # deeper nodes never served us; stop instead of bouncing
                        break
                    # The relay rewrote the child address to its own port.
                    target = ("127.0.0.1", int.from_bytes(data[7:9], "big"))
                    state = "hello"
                    last_hello = 0.0
                    id_started = now
                    init_sends = 0
                    id_answered = True
                    redirect_deadline = now + REDIRECT_WAIT
                    # Ask the peer that redirected us to punch the target for us
                    # (protocol_123.md, PUNCH): peer_address = the peer, i.e. our
                    # root route, target_address = the node it redirected us to.
                    # The relay rewrites exactly those two sockaddrs, so the peer
                    # learns the real target and sends it a PUNCH carrying us.
                    punch_request = b"\x01" + \
                        sockaddr((self.public_ip, relay_port)) + \
                        sockaddr((self.public_ip, target[1])) + bytes.fromhex("000000bc")
                    for index in range(PUNCH_REQUEST_REPEAT):
                        sock.sendto(punch_request, root)
                        if index + 1 < PUNCH_REQUEST_REPEAT:
                            time.sleep(PUNCH_REQUEST_GAP)
                elif data[0] == INIT_ERROR:
                    # The build marker was accepted and the request itself was
                    # refused (spectating disabled, game state).
                    id_answered = False
                    id_started = 0.0
                    init_sends = 0
                elif data[0] == INIT_SUCCESS:
                    state = "watch"
                    last_send = 0.0
                    reachable = True
                    id_answered = True
                    redirect_deadline = 0.0
                    # This exact marker reached a live host: remember it for
                    # this host and, when it is not one of the known ids, keep
                    # it in front of the rotation as well.
                    if game_id_index < len(plan):
                        marker = plan[game_id_index][0]
                        self.remember_host_game_id(host_key, marker)
                        if accepted is not None:
                            accepted.append(marker)
                        if marker not in SPECTATE_GAME_IDS:
                            self.learn_game_id(marker, accepted=True)
                elif data[0] == HOST_GAME and len(data) > 3 and data[1] == GAME_MATCH:
                    match_ids = parse_match_ids(data)
                    incompatible = incompatible_match_reason(match_ids)
                    if match_ids:
                        characters = parse_game_match(data)
        except OSError:
            pass
        finally:
            try:
                sock.sendto(bytes([QUIT]), target)
            except OSError:
                pass
            sock.close()
        return characters, reachable, incompatible

    def record_probe_result(self, key, characters, reachable, incompatible=""):
        """Use one probe's outcome to decide whether the game stays listed.

        Reaching INIT_SUCCESS means the match can be watched (even when no
        characters are known yet, for instance while the players are still in
        the character select screen). Repeatedly failing means nobody can
        connect, so the entry is hidden from the hostlist; probing continues
        and the entry comes back as soon as a handshake succeeds. A match whose
        host runs a character mod is hidden for good, because entering it
        crashes unmodified clients while the watch scene loads.
        """
        with self.lock:
            game = self.games.get(key)
            if not game:
                return
            if incompatible and not game.get("incompatible"):
                game["incompatible"] = incompatible
                game["spectatable"] = False
                print("Spectator hub: hiding incompatible game {} vs {} ({}; port {})".format(
                    game["host_name"], game["client_name"], incompatible, game["port"]), flush=True)
            if game.get("incompatible"):
                return
            if reachable:
                game["probe_failures"] = 0
                game["verified"] = True
                if not game["spectatable"]:
                    game["spectatable"] = True
                    print("Spectator hub: {} vs {} is connectable again".format(
                        game["host_name"], game["client_name"]), flush=True)
                if characters:
                    changed = characters != (
                        game.get("host_character", ""), game.get("client_character", ""))
                    game["host_character"], game["client_character"] = characters
                    game["probe_done"] = True
                    if changed:
                        print("Spectator hub: detected {} ({}) vs {} ({}) on port {}".format(
                            game["host_name"], characters[0], game["client_name"],
                            characters[1], game["port"]), flush=True)
                return
            game["probe_failures"] = game.get("probe_failures", 0) + 1
            if (HIDE_AFTER_FAILURES and game["spectatable"] and
                    game["probe_failures"] >= HIDE_AFTER_FAILURES):
                game["spectatable"] = False
                print("Spectator hub: hiding unconnectable game {} vs {} (port {})".format(
                    game["host_name"], game["client_name"], game["port"]), flush=True)

    def probe_candidates(self, now):
        """Matches that still need their characters, due for their one probe.

        A match is probed at most once, and only while its characters are
        unknown: they cannot change during a match, and each session occupies
        the host's only spectator slot. A match whose characters already arrived
        - from its probe or from a real spectator session - is never probed. A
        match a real client is currently watching is left for that session and
        keeps waiting for its own probe.
        """
        candidates = []
        if not self.probe_enabled:
            return candidates
        with self.lock:
            if len(self.probe_inflight) >= PROBE_WORKERS:
                return candidates
            for key, game in self.games.items():
                if self.probe_only and not any(
                        name in game["host_name"].lower() or name in game["client_name"].lower()
                        for name in self.probe_only):
                    continue
                if game.get("incompatible") or game.get("probe_done"):
                    continue
                if game.get("probe_attempts"):
                    continue
                if any(address[0] != "127.0.0.1" and viewer.get("spectator_ready")
                       for address, viewer in game["viewers"].items()):
                    # A real client already opened this match, so its session
                    # carries the match data and the probe is not needed. A
                    # client whose attempt is still failing (no INIT_SUCCESS)
                    # must not block the match's one probe.
                    continue
                if key in self.probe_inflight:
                    continue
                if now < game.get("probe_after", 0.0):
                    continue
                game["probe_attempts"] = 1
                candidates.append((key, game["port"]))
                if len(self.probe_inflight) + len(candidates) >= PROBE_WORKERS:
                    break
        return candidates

    def run_probe(self, key, relay_port):
        try:
            with self.lock:
                game = self.games.get(key)
                authoritative = game and game.get("game_id")
                host_key = game and (game.get("host_ip") or game["target"][1])
            # An id published by the lobby comes from the host's own memory; a
            # cached one was accepted by this host before. Either only reorders
            # the known ids, and an unknown mod is not guessed for at all.
            preferred_game_id = authoritative or self.host_game_id(host_key)
            with self.lock:
                game = self.games.get(key)
                if game is not None:
                    print("Spectator hub: probing {} vs {} (port {}, marker {}, attempt {})".format(
                        game["host_name"], game["client_name"], relay_port,
                        preferred_game_id[:1].hex() if preferred_game_id else "any",
                        game.get("probe_attempts", 1)), flush=True)
            accepted = []
            characters, reachable, incompatible = self.probe_characters(
                relay_port, preferred_game_id, host_key, accepted=accepted)
            if accepted:
                # The marker a live host answered to is ground truth: it is what
                # a client must send to open this match, so publish it.
                with self.lock:
                    game = self.games.get(key)
                    if game is not None and game.get("game_id") != accepted[0]:
                        game["game_id"] = accepted[0]
                        print("Spectator hub: {} vs {} answers build marker {}".format(
                            game["host_name"], game["client_name"],
                            accepted[0][:1].hex()), flush=True)
            self.record_probe_result(key, characters, reachable, incompatible)
        except Exception as error:  # keep one broken probe from killing the loop
            print("Spectator hub: probe failed for {}: {}".format(key, error), flush=True)
        finally:
            with self.lock:
                self.probe_inflight.discard(key)

    def probe_loop(self):
        while True:
            time.sleep(1.0)
            for key, relay_port in self.probe_candidates(time.monotonic()):
                with self.lock:
                    self.probe_inflight.add(key)
                threading.Thread(target=self.run_probe, args=(key, relay_port),
                                 daemon=True).start()

    def fetch_konni(self):
        """Read Konni's public game list, normalised to what the client expects."""
        request = urllib.request.Request(self.konni_url, headers={"User-Agent": "SokuLobbies/1.0"})
        with urllib.request.urlopen(request, timeout=KONNI_TIMEOUT) as response:
            entries = json.loads(response.read().decode("utf-8", "replace"))
        if not isinstance(entries, list):
            raise ValueError("konni list is not a list")
        games = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            ip = str(entry.get("ip") or "")[:64]
            if ":" not in ip:
                continue
            started = bool(entry.get("started", True))
            game = dict(started=started, spectatable=bool(entry.get("spectatable", True)),
                        host_name=str(entry.get("host_name") or "?")[:80],
                        client_name=str(entry.get("client_name") or "?")[:80],
                        ip=ip, konni=True)
            if started:
                game.update(
                    verified=False,
                    host_character=str(entry.get("host_character") or ""),
                    client_character=str(entry.get("client_character") or ""),
                    host_country=str(entry.get("host_country") or ""),
                    client_country=str(entry.get("client_country") or ""),
                    host_build="")
            else:
                game.update(host_country=str(entry.get("host_country") or ""),
                            message=str(entry.get("message") or "")[:160],
                            autopunch=bool(entry.get("autopunch", False)),
                            ranked=bool(entry.get("ranked", False)))
            games.append(game)
        return games

    def konni_loop(self):
        while True:
            try:
                games = self.fetch_konni()
                with self.lock:
                    changed = len(games) != len(self.konni_games)
                    self.konni_games = games
                    self.konni_last = time.monotonic()
                    self.konni_error = ""
                if changed:
                    print("Spectator hub: forwarded {} games from {}".format(
                        len(games), self.konni_url), flush=True)
            except Exception as error:
                with self.lock:
                    if self.konni_error != str(error):
                        self.konni_error = str(error)
                        print("Spectator hub: konni list unavailable ({}); keeping {}".format(
                            error, len(self.konni_games)), flush=True)
            time.sleep(KONNI_REFRESH)

    def list_games(self):
        with self.lock:
            if self.konni_only:
                return list(self.konni_games)
            result = []
            for game in self.games.values():
                if not game["spectatable"]:
                    continue
                result.append(dict(started=True, spectatable=True,
                                   verified=bool(game.get("verified")),
                                   host_name=game["host_name"], client_name=game["client_name"],
                                   host_character=game.get("host_character", ""),
                                   client_character=game.get("client_character", ""),
                                   host_country=game.get("host_country", ""),
                                   client_country=game.get("client_country", ""),
                                   # The build marker a spectator must send to be
                                   # accepted; a client whose own marker differs
                                   # cannot open this match.
                                   host_build=(game.get("game_id") or b"")[:1].hex(),
                                   ip="{}:{}".format(self.public_ip, game["port"])))
            for entry in self.hosts.values():
                result.append(dict(started=False, host_name=entry["name"],
                                   host_country="", message=entry["message"],
                                   autopunch=False, ranked=False,
                                   ip="{}:{}".format(entry["host"], entry["port"])))
            # what the client could not see by itself is forwarded from Konni,
            # skipping the games this relay already reports (same players)
            seen = {(game.get("host_name", ""), game.get("client_name", ""))
                    for game in result}
            for entry in self.konni_games:
                key = (entry.get("host_name", ""), entry.get("client_name", ""))
                if entry["started"] and key in seen:
                    continue
                seen.add(key)
                result.append(entry)
            return result

    def add_host(self, data, source):
        if self.konni_only:
            # The client registers with the public list directly; this relay has
            # no hostlist of its own in this mode.
            return True
        try:
            host = ipaddress.IPv4Address(data["host"])
            port = int(data["port"])
            if not host.is_global or not 1 <= port <= 65535:
                return False
            name = str(data["profile_name"])[:80]
            message = str(data.get("message", ""))[:160]
        except (KeyError, ValueError, TypeError):
            return False
        now = time.monotonic()
        with self.lock:
            if now - self.last_put.get(source, 0) < 15:
                return False
            self.last_put[source] = now
            if len(self.hosts) >= 256 and (str(host), port) not in self.hosts:
                return False
            self.hosts[(str(host), port)] = dict(host=str(host), port=port, name=name,
                                                  message=message, last=now)
        return True

    def run(self):
        hub = self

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
                self.reply(200 if hub.add_host(data, self.client_address[0]) else 400, {})

            def log_message(self, fmt, *args):
                print("HTTP {} {}".format(self.client_address[0], fmt % args), flush=True)

        http = ThreadingHTTPServer((self.bind, self.http_port), Handler)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        threading.Thread(target=self.probe_loop, daemon=True).start()
        threading.Thread(target=self.country_loop, daemon=True).start()
        if self.konni_url:
            threading.Thread(target=self.konni_loop, daemon=True).start()
        if self.connect_log:
            threading.Thread(target=self.region_log_loop, daemon=True).start()
        print("Hostlist HTTP :{}; control 127.0.0.1:{}; relay UDP {}-{}; region db {}; lobby log {}".format(
            self.http_port, self.control_port, self.ports.start, self.ports.stop - 1,
            self.geo_database if self.geo_enabled else "disabled",
            self.connect_log or "disabled"), flush=True)
        while True:
            for key, _ in self.selector.select(timeout=1):
                kind, *details = key.data
                with self.lock:
                    if kind == "control":
                        self.receive_control()
                    elif kind == "listener":
                        self.receive_viewer(details[0], details[1])
                    else:
                        self.receive_upstream(details[0], details[1], details[2])
            with self.lock:
                self.cleanup(time.monotonic())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--public-ip", required=True)
    parser.add_argument("--http-port", type=int, default=5500)
    parser.add_argument("--control-port", type=int, default=18081)
    parser.add_argument("--first-port", type=int, default=5501)
    parser.add_argument("--last-port", type=int, default=5599)
    parser.add_argument("--konni-only", action="store_true",
                        help="forward the public game list and publish nothing of "
                             "our own (no relay ports, no probing)")
    parser.add_argument("--konni-url", default=KONNI_URL,
                        help="forward this public game list to clients (default {})".format(KONNI_URL))
    parser.add_argument("--no-konni", action="store_true",
                        help="do not forward the public game list")
    parser.add_argument("--probe-only", action="append", metavar="NAME",
                        help="only probe matches whose host or client name contains "
                             "NAME (repeatable); everything else is still listed and "
                             "still watchable")
    parser.add_argument("--no-probe", action="store_true",
                        help="serve the hostlist and relay spectators, but never "
                             "open a session of our own to read characters")
    parser.add_argument("--debug-viewer")
    parser.add_argument("--debug-all", action="store_true")
    parser.add_argument("--geo-tool", default=GEO_TOOL)
    parser.add_argument("--geo-database", default=GEO_DATABASE)
    parser.add_argument("--connect-log", default=CONNECT_LOG)
    args = parser.parse_args()
    Hub(args.bind, args.public_ip, args.http_port, args.control_port,
        args.first_port, args.last_port, probe=not args.no_probe,
        probe_only=args.probe_only,
        konni_url=None if args.no_konni else args.konni_url,
        konni_only=args.konni_only,
        debug_viewer=args.debug_viewer,
        debug_all=args.debug_all, geo_tool=args.geo_tool,
        geo_database=args.geo_database, connect_log=args.connect_log).run()
