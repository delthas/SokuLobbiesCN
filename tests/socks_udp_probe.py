"""Probe authenticated SOCKS5 UDP egress and peer-initiated return traffic.

The INI password is read locally and never printed. This is a diagnostic tool,
not part of the game Mod.
"""

import argparse
import configparser
import os
import socket
import struct
import time


def exact(sock, count):
    data = b""
    while len(data) < count:
        part = sock.recv(count - len(data))
        if not part:
            raise RuntimeError("SOCKS control connection closed")
        data += part
    return data


def server(bind_address):
    first = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    second = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    first.bind((bind_address, 19000))
    second.bind((bind_address, 19001))
    first.settimeout(60)
    payload, sender = first.recvfrom(1024)
    print("server first source", sender, "bytes", len(payload), flush=True)
    first.sendto(b"reply-known", sender)
    time.sleep(0.3)
    second.sendto(b"reply-new-source", sender)
    print("server sent both replies", flush=True)


def client(ini_path, target_address, via_sidecar, stun, stun_host, stun_port):
    ini = configparser.ConfigParser()
    ini.read(ini_path, encoding="utf-8")
    proxy = ini["Proxy"]
    host = proxy["Host"]
    port = int(proxy["Port"])
    username = proxy["Username"].encode("utf-8")
    password = proxy["Password"].encode("utf-8")
    if not username or not password or len(username) > 255 or len(password) > 255:
        raise RuntimeError("missing/invalid private credentials")
    control = socket.create_connection((host, port), timeout=5)
    control.settimeout(5)
    control.sendall(b"\x05\x01\x02")
    if exact(control, 2) != b"\x05\x02":
        raise RuntimeError("username/password method rejected")
    control.sendall(b"\x01" + bytes([len(username)]) + username + bytes([len(password)]) + password)
    if exact(control, 2) != b"\x01\x00":
        raise RuntimeError("authentication rejected")
    control.sendall(b"\x05\x03\x00\x01\x00\x00\x00\x00\x00\x00")
    reply = exact(control, 4)
    if reply != b"\x05\x00\x00\x01":
        raise RuntimeError("UDP ASSOCIATE rejected")
    address = exact(control, 4)
    relay_port = struct.unpack("!H", exact(control, 2))[0]
    relay = (control.getpeername()[0], relay_port)
    print("relay", relay, "advertised", socket.inet_ntoa(address), flush=True)
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("", 0))
    udp.settimeout(3)
    payload = b"probe"
    target_port = 19000
    if stun:
        target_address = socket.gethostbyname(stun_host)
        target_port = stun_port
        payload = struct.pack("!HHI12s", 1, 0, 0x2112A442, os.urandom(12))
    socks_target_port = target_port
    socks_target_address = target_address
    if via_sidecar:
        payload = struct.pack("!6sBI4sHH", b"SLUDP1", 1, 123,
                              socket.inet_aton(target_address), target_port, len(payload)) + payload
        socks_target_port = 10800
        socks_target_address = proxy.get("RelayTargetIP", "10.0.8.10")
    frame = b"\x00\x00\x00\x01" + socket.inet_aton(socks_target_address) + struct.pack("!H", socks_target_port) + payload
    udp.sendto(frame, relay)
    for _ in range(2):
        try:
            packet, source = udp.recvfrom(1024)
        except socket.timeout:
            print("no further reply", flush=True)
            break
        if len(packet) < 10 or packet[:4] != b"\x00\x00\x00\x01":
            print("invalid relay frame from", source, flush=True)
            continue
        origin = (socket.inet_ntoa(packet[4:8]), struct.unpack("!H", packet[8:10])[0])
        payload = packet[10:]
        if via_sidecar and payload.startswith(b"SLUDP1") and len(payload) >= 19:
            magic, command, socket_id, ip, port, length = struct.unpack_from("!6sBI4sHH", payload)
            origin = (socket.inet_ntoa(ip), port)
            payload = payload[19:]
            print("sidecar command", command, "socket", socket_id, flush=True)
        if stun and len(payload) >= 32 and payload[:2] == b"\x01\x01":
            index = 20
            while index + 4 <= len(payload):
                attr_type, attr_length = struct.unpack_from("!HH", payload, index)
                body = payload[index + 4:index + 4 + attr_length]
                if attr_type == 0x0020 and len(body) >= 8 and body[1] == 1:
                    mapped_port = struct.unpack_from("!H", body, 2)[0] ^ 0x2112
                    mapped_ip = socket.inet_ntoa(bytes(a ^ b for a, b in zip(body[4:8], b"\x21\x12\xa4\x42")))
                    print("STUN observed server egress", mapped_ip, mapped_port, flush=True)
                    break
                index += 4 + ((attr_length + 3) & ~3)
            break
        print("client reply", origin, payload.decode("ascii", "replace"), flush=True)
    udp.close()
    control.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["server", "client"])
    parser.add_argument("value", help="server bind IP or client private INI path")
    parser.add_argument("--target", default="10.0.8.10")
    parser.add_argument("--via-sidecar", action="store_true")
    parser.add_argument("--stun", action="store_true")
    parser.add_argument("--stun-host", default="stun.cloudflare.com")
    parser.add_argument("--stun-port", type=int, default=3478)
    args = parser.parse_args()
    if args.mode == "server":
        server(args.value)
    else:
        client(args.value, args.target, args.via_sidecar, args.stun,
               args.stun_host, args.stun_port)
