"""Opt-in integration lab: TCP test-lobby clients and a deterministic UDP game.

Run only against a dedicated test lobby/hub. Konni registration is performed by
the hub's normal publisher, never by this script. Synthetic games are explicitly
named SLTEST, and are torn down with native QUIT packets.
"""
import argparse
import collections
import json
import socket
import struct
import threading
import time
import urllib.request
import zlib

GUID = bytes.fromhex("6c7365d9ffc46e488d7ca19231347295")
SR_GUID = bytes.fromhex("647365d9ffc46e488d7ca19231347295")
UNLINKED_GUID = bytes.fromhex("46c967c8acf2444db8b1eceed4d5404a")
SIZES = {1: 2161, 2: 97, 3: 5, 4: 2049, 5: 6, 6: 15, 7: 5,
         8: 68, 9: 1, 10: 36, 11: 34, 12: 1249, 13: 9, 14: 5, 15: 1025, 16: 6}


def log(event, **fields):
    print(json.dumps(dict(event=event, time=time.time(), **fields)), flush=True)


def cstr(value, size, encoding="utf-8"):
    return value.encode(encoding)[:size - 1].ljust(size, b"\0")


def sockaddr(peer):
    return struct.pack("<H", 2) + struct.pack("!H", peer[1]) + socket.inet_aton(peer[0]) + bytes(8)


def address(raw):
    return socket.inet_ntoa(raw[4:8]), int.from_bytes(raw[2:4], "big")


def fetch(url):
    with urllib.request.urlopen(url, timeout=8) as response:
        return json.load(response)


class NativeGame:
    def __init__(self, port, host, client, fixture=None, spectate_flags=17, giuroll_heartbeat=False, profile_encoding="utf-8", ipv6_parent=False):
        self.ipv6_parent = ipv6_parent
        self.sock = socket.socket(socket.AF_INET6 if ipv6_parent else socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("::1" if ipv6_parent else "0.0.0.0", port + 1))
        self.sock.settimeout(.04)
        self.root = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.root.bind(("0.0.0.0", port))
        self.root.settimeout(.04)
        self.port, self.host, self.client = port, host, client
        self.spectate_flags = spectate_flags
        self.giuroll_heartbeat = giuroll_heartbeat
        self.profile_encoding = profile_encoding
        self.peer_packets = collections.Counter()
        self.peers, self.counts = {}, collections.Counter()
        self.running, self.started = True, time.monotonic()
        self.match_id, self.characters = 1, (0, 15)
        self.fixture = json.load(open(fixture)) if fixture else None
        if self.fixture:
            packet = bytes.fromhex(self.fixture["match"])
            offset, chars = 2, []
            for _ in range(2):
                chars.append(packet[offset]); offset += 5 + packet[offset + 3] * 2
            self.match_id, self.characters = packet[offset + 6], chars
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.root_thread = threading.Thread(target=self.run_root, daemon=True)
        self.root_thread.start()
        self.thread.start()

    def run_root(self):
        # A busy native 1P redirects to 2P; it cannot accept a spectator as
        # though it were an idle host. Keep both UDP identities in the lab.
        while self.running:
            try:
                data, peer = self.root.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) == 37 and data[0] == 1:
                if self.ipv6_parent:
                    self.root.sendto(b"\x36\x05" + bytes(4) + socket.inet_pton(socket.AF_INET6, "::1") +
                                     struct.pack("!H", self.port + 1), peer)
                    continue
                destination = address(data[17:33])
                if destination[1] == self.port + 1:
                    self.sock.sendto(b"\x03", peer)
                else:
                    child = (address(data[1:17])[0], self.port + 1)
                    self.root.sendto(b"\x08" + struct.pack("<I", 1) + sockaddr(child) + bytes(48), peer)

    def match(self):
        if self.fixture:
            return bytes.fromhex(self.fixture["match"])
        cards = [0] * 4 + [1] * 4 + [100] * 4 + [101] * 4 + [200] * 4
        def player(character):
            return bytes([character, 0, 0, 20]) + struct.pack("<20H", *cards) + b"\0"
        return b"\x0d\x04" + b"".join(player(c) for c in self.characters) + b"\x00\x00" + struct.pack("<I", 12345) + bytes([self.match_id])

    def run(self):
        next_chain = next_heartbeat = 0
        while self.running:
            try:
                data, peer = self.sock.recvfrom(2048)
            except socket.timeout:
                data, peer = b"", None
            except OSError:
                break
            if data:
                self.counts[data[:2].hex()] += 1
                self.peer_packets[peer] += 1
                if peer[0] != "127.0.0.1" and (self.peer_packets[peer] <= 40 or data == b"\x0b"):
                    log("native-wire", peer=peer, packet=data.hex())
                if len(data) == 37 and data[0] == 1:
                    self.sock.sendto(b"\x03", peer)
                elif len(data) == 65 and data[0] == 5 and data[1:17] in (GUID, SR_GUID, UNLINKED_GUID) and data[25] == 0:
                    repeated = peer in self.peers
                    self.peers[peer] = time.monotonic()
                    # Native captures include a nonzero profile-data marker at
                    # byte 12 (0x20), before the two fixed-width profile names.
                    # Zero here made the synthetic peer unlike the real game.
                    success = b"\x06" + bytes(4) + struct.pack("<IHH", self.spectate_flags, 68, 0x2000) + cstr(self.host, 32, self.profile_encoding) + cstr(self.client, 32, self.profile_encoding) + bytes(4)
                    self.sock.sendto(success[:9] if repeated else success, peer)
                elif peer in self.peers:
                    self.peers[peer] = time.monotonic()
                    if data == b"\x0b":
                        del self.peers[peer]
                    elif data[:2] == b"\x0e\x0b" and len(data) == 7:
                        frame, match = struct.unpack("<IB", data[2:])
                        if match != self.match_id or frame == 0xffffffff:
                            self.sock.sendto(self.match(), peer)
                            if frame == 0xffffffff:
                                current = max(2, int((time.monotonic() - self.started) * 60) * 2)
                                count = min(100, current)
                                packed = zlib.compress(struct.pack("<IIBB", current, 0, self.match_id, count) + bytes(count * 2))
                                self.sock.sendto(b"\x0d\x09" + bytes([len(packed)]) + packed, peer)
                        elif self.fixture:
                            response = next((x for x in self.fixture["replays"] if x["first"] <= frame < x["end"]), None)
                            if response:
                                self.sock.sendto(bytes.fromhex(response["data"]), peer)
                            else:
                                # A live parent still answers at its current
                                # cursor. Silence here would test an upstream
                                # timeout, not the relay's interoperability.
                                packed = zlib.compress(struct.pack("<IIBB", frame, 0, self.match_id, 0))
                                self.sock.sendto(b"\x0d\x09" + bytes([len(packed)]) + packed, peer)
                        else:
                            # Wire cursors, like count, use 16-bit player-input
                            # units (two per simulation frame).
                            current = max(2, int((time.monotonic() - self.started) * 60) * 2)
                            end = max(frame, min(frame + 100, current))
                            count = max(0, min(100, end - frame))
                            payload = struct.pack("<IIBB", end, 0, self.match_id, count) + bytes(count * 2)
                            packed = zlib.compress(payload)
                            self.sock.sendto(b"\x0d\x09" + bytes([len(packed)]) + packed, peer)
            if time.monotonic() >= next_chain:
                for p in list(self.peers):
                    self.sock.sendto(b"\x04\x04\x00\x00\x00", p)
                next_chain = time.monotonic() + .5
            if self.giuroll_heartbeat and time.monotonic() >= next_heartbeat:
                for p in list(self.peers):
                    self.sock.sendto(b"\x43\x01\x01", p)
                next_heartbeat = time.monotonic() + .05

    def close(self):
        for peer in list(self.peers):
            self.sock.sendto(b"\x0b", peer)
        self.running = False
        self.thread.join(1)
        self.root_thread.join(1)
        self.sock.close()
        self.root.close()
        log("native-closed", port=self.port, packets=dict(self.counts))


class LobbyClient:
    def __init__(self, port, name, preference, native_port=None, native_host="127.0.0.1"):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=4)
        self.sock.settimeout(.2)
        self.send_lock = threading.Lock()
        self.native_port, self.name = native_port, name
        self.native_host = native_host
        self.running, self.joined, self.error = True, threading.Event(), None
        hello = b"\0" + struct.pack("<I", 0x1000e) + GUID + bytes(4) + struct.pack("<Q", time.time_ns() & 0x7fffffffffffffff)
        hello += cstr("SLTEST integration", 64) + cstr(name, 128) + bytes(32 + 28) + bytes([preference])
        assert len(hello) == 286
        self.send(hello)
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        if not self.joined.wait(5):
            raise RuntimeError("Lobby handshake failed: {} {}".format(name, self.error))

    def send(self, data):
        with self.send_lock:
            self.sock.sendall(data)

    def run(self):
        buffer, next_ping = b"", 0
        try:
            while self.running:
                if time.monotonic() >= next_ping:
                    self.send(b"\x09")
                    next_ping = time.monotonic() + 5
                try:
                    chunk = self.sock.recv(16384)
                    if not chunk: break
                    buffer += chunk
                except socket.timeout:
                    continue
                while buffer:
                    length = SIZES.get(buffer[0])
                    if length is None: raise RuntimeError("unknown lobby opcode {}".format(buffer[0]))
                    if len(buffer) < length: break
                    packet, buffer = buffer[:length], buffer[length:]
                    if packet[0] == 1:
                        self.id = int.from_bytes(packet[1:5], "little")
                        self.joined.set()
                    elif packet[0] == 4:
                        raise RuntimeError(packet[1:].split(b"\0")[0].decode("utf-8", "replace"))
                    elif packet[0] == 7 and self.native_port:
                        self.send(b"\x08\0" + cstr(self.native_host, 16) + struct.pack("<H", self.native_port) + bytes(48))
                        log("lobby-game-start", name=self.name, native_port=self.native_port)
        except (OSError, RuntimeError) as error:
            self.error = str(error)
            if self.running: log("lobby-client-error", name=self.name, error=self.error)

    def close(self):
        self.running = False
        try:
            self.send(b"\x0e" + bytes(4))
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError: pass
        self.sock.close()
        self.thread.join(1)


def watch(endpoint, guid, public_ip, duration=5):
    """Independent real UDP spectator; no fabricated GET or network responses."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(.05)
    target, parent, state = endpoint, None, "hello"
    # Native discovery requests the latest GAME_MATCH with frame UINT32_MAX,
    # match zero. A made-up future match ID is silently ignored by Konni.
    frame, match, replays, characters = 0xffffffff, 0, 0, None
    trace = collections.Counter()
    deadline, next_send, next_chain = time.monotonic() + duration + 8, 0, 0
    watched_at = None
    def send(data, destination):
        wire = ("127.0.0.1", destination[1]) if destination[0] == public_ip else destination
        sock.sendto(data, wire)
    try:
        while time.monotonic() < deadline:
            now = time.monotonic()
            if watched_at and now - watched_at >= duration: break
            if now >= next_send:
                if state == "hello":
                    if parent: send(b"\x01" + sockaddr(parent) + sockaddr(target) + bytes(4), parent)
                    send(b"\x01" + sockaddr(target) * 2 + bytes(4), target)
                elif state == "init":
                    send(b"\x05" + guid + bytes.fromhex("3baa016e2800fc30") + bytes(40), target)
                else:
                    send(b"\x0e\x0b" + struct.pack("<IB", frame, match), target)
                next_send = now + .1
            if state == "watch" and now >= next_chain:
                send(b"\x04\x04\x00\x00\x00", target)
                next_chain = now + .5
            try: packet, source = sock.recvfrom(2048)
            except socket.timeout: continue
            trace[(source, packet[:2].hex(), len(packet))] += 1
            if packet[:1] in (b"\x03", b"\x06", b"\x08") and trace[(source, packet[:2].hex(), len(packet))] <= 2:
                log("probe-handshake", entry=endpoint, target=target, source=source, packet=packet.hex()[:150])
            if packet[:1] == b"\x01":
                sock.sendto(b"\x03", source)
            elif packet == b"\x03" and state == "hello":
                state, next_send = "init", 0
            elif packet[:1] == b"\x08" and len(packet) == 69:
                parent, target, state, next_send = target, address(packet[5:21]), "hello", 0
            elif packet[:1] == b"\x06" and len(packet) == 81:
                state, watched_at, next_send = "watch", watched_at or now, 0
            elif packet[:2] == b"\x0d\x04":
                offset, chars = 2, []
                for _ in range(2):
                    chars.append(packet[offset]); offset += 5 + packet[offset + 3] * 2
                if match != packet[offset + 6] or frame == 0xffffffff:
                    frame = 0
                characters, match, next_send = chars, packet[offset + 6], 0
            elif packet[:2] == b"\x0d\x09":
                raw = zlib.decompress(packet[3:])
                if raw[8] == match and raw[9] and int.from_bytes(raw[:4], "little") > frame:
                    frame, replays = int.from_bytes(raw[:4], "little"), replays + 1
            elif packet == b"\x0b":
                raise RuntimeError("spectator parent quit")
        if not watched_at or not characters or replays < 2:
            raise RuntimeError("No sustained replay: entry={} target={} state={} chars={} replays={} frame={} trace={}".format(endpoint, target, state, characters, replays, frame, dict(trace)))
        return dict(endpoint=endpoint, characters=characters, replays=replays, frame=frame)
    finally:
        send(b"\x0b", target)
        sock.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--lobby-port", type=int, default=6011)
    parser.add_argument("--hub-url", default="http://127.0.0.1:5504/games")
    parser.add_argument("--public-ip", default="43.136.23.115")
    parser.add_argument("--native-port", type=int, default=5701)
    parser.add_argument("--cycles", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=80)
    parser.add_argument("--settle", type=int, default=6)
    parser.add_argument("--replay-fixture", help="Original match/replay datagrams extracted from a retained PCAP")
    parser.add_argument("--spectate-flags", type=int, choices=(16, 17), default=17,
                        help="Protocol-only native-parent role comparison, never applied to real games")
    parser.add_argument("--giuroll-heartbeat", action="store_true",
                        help="Inject captured Giuroll sideband for a controlled legacy-viewer comparison")
    parser.add_argument("--native-profile-suffix", default="")
    parser.add_argument("--native-profile-encoding", choices=("utf-8", "gbk", "cp932"), default="utf-8")
    parser.add_argument("--watch-duration", type=int, default=5)
    parser.add_argument("--ipv6-parent", action="store_true", help="Test a local IPv6Map handoff upstream behind the public IPv4 gateway")
    parser.add_argument("--hold-only", type=int, default=0, help="Keep the test game alive for an independent external spectator")
    args = parser.parse_args()
    for cycle in range(args.cycles):
        name = "SLTEST{}{}".format(int(time.time()) % 100000, cycle)
        host_name, client_name = name + "H", name + "C"
        profiles = (host_name + args.native_profile_suffix, client_name + args.native_profile_suffix)
        expected_profiles = tuple(cstr(x, 32, args.native_profile_encoding).split(b"\0", 1)[0].decode("cp932", "replace") for x in profiles)
        native, clients = NativeGame(args.native_port, *profiles, args.replay_fixture,
                                    args.spectate_flags, args.giuroll_heartbeat, args.native_profile_encoding,
                                    args.ipv6_parent), []
        try:
            clients.append(LobbyClient(args.lobby_port, host_name, 1, args.native_port))
            clients.append(LobbyClient(args.lobby_port, client_name, 0))
            # Match the real client's hosting registration, including the
            # advertised Giuroll mode. The only PUT here targets the test hub;
            # the production publisher code owns every request to Konni.
            payload = json.dumps(dict(host="127.0.0.1", port=args.native_port, profile_name=host_name,
                message="[+GR0.6-62FPS] SLTEST automated integration | casual")).encode()
            request = urllib.request.Request(args.hub_url, data=payload, method="PUT", headers={
                "Content-Type": "application/json", "Authorization": "Bearer a4e9c701d83b4f2695ac7e1d0b38f642"})
            with urllib.request.urlopen(request, timeout=8) as response:
                if response.getcode() != 200: raise RuntimeError("test hosting registration failed")
            for client in clients: client.send(b"\x07" + struct.pack("<I", 0))
            deadline, own, remote = time.monotonic() + args.timeout, None, None
            while time.monotonic() < deadline:
                for entry in fetch(args.hub_url):
                    if entry.get("host_name") == host_name and entry.get("started"): own = entry
                for entry in fetch("https://konni.delthas.fr/games"):
                    if entry.get("host_name") == expected_profiles[0]:
                        remote = entry
                        if entry.get("started") and entry.get("host_character"): break
                if own and remote and remote.get("started") and remote.get("host_character"): break
                time.sleep(2)
            log("api-result", own=own, konni=remote)
            if args.hold_only:
                log("external-ready", own=own, konni=remote)
                time.sleep(args.hold_only)
                continue
            if not own or not remote or not remote.get("started") or not remote.get("host_character"):
                raise RuntimeError("Konni did not establish this fresh test match")
            settle_until, stable, last = time.monotonic() + args.timeout, 0, None
            while time.monotonic() < settle_until:
                rows = [x for x in fetch("https://konni.delthas.fr/games") if x.get("host_name") == expected_profiles[0]]
                still_visible = next((x for x in rows if x.get("started") and x.get("host_character")), None)
                identity = still_visible and still_visible["ip"]
                if identity != last: log("settled-candidates", entries=rows)
                stable = stable + 1 if identity and identity == last else 0
                last = identity
                if still_visible and stable >= 3:
                    remote = still_visible
                    break
                time.sleep(2)
            else:
                raise RuntimeError("Konni entry never became stable")
            log("settled-konni", entry=remote)
            metadata_ok = remote.get("client_name") == expected_profiles[1]
            log("metadata-check", passed=metadata_ok,
                expected_client=expected_profiles[1], actual_client=remote.get("client_name"))
            errors, result = [], []
            def probe(entry, guid):
                try:
                    host, port = entry["ip"].rsplit(":", 1)
                    result.append(watch((host, int(port)), guid, args.public_ip, args.watch_duration))
                except Exception as error: errors.append(str(error))
            threads = [threading.Thread(target=probe, args=(own, GUID)), threading.Thread(target=probe, args=(remote, SR_GUID))]
            for thread in threads: thread.start()
            for thread in threads: thread.join(args.watch_duration + 12)
            if errors or len(result) != 2 or not metadata_ok: raise RuntimeError("Concurrent spectators or metadata failed: {} {}".format(errors, result))
            after = next((x for x in fetch("https://konni.delthas.fr/games")
                          if x.get("ip") == remote["ip"] and x.get("host_name") == expected_profiles[0]
                          and x.get("client_name") == expected_profiles[1] and x.get("started")), None)
            if not after: raise RuntimeError("Konni entry disappeared during independent replay")
            log("cycle-pass", cycle=cycle, spectators=result)
        finally:
            native.close()
            for client in clients: client.close()
        time.sleep(2)


if __name__ == "__main__":
    main()
