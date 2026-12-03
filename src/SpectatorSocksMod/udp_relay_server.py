"""Private UDP relay reached through the authenticated SOCKS5 UDP association.

Bind to the server's private IPv4 address on UDP/10800. The cloud NAT/security
group must also expose public UDP/10800. No credentials are stored here: only
the local Dante daemon can submit framed client traffic from its private IP.
"""

import argparse
import collections
import socket
import struct
import time


MAGIC = b"SLUDP1"
HEADER = struct.Struct("!6sBI4sHH")
OUTBOUND = 1
INBOUND = 2
MAX_PAYLOAD = 4096
ROUTE_TTL = 90


def make_frame(command, socket_id, endpoint, payload):
    return HEADER.pack(
        MAGIC, command, socket_id, socket.inet_aton(endpoint[0]),
        endpoint[1], len(payload)
    ) + payload


def parse_frame(data):
    if len(data) < HEADER.size:
        return None
    magic, command, socket_id, ip, port, length = HEADER.unpack_from(data)
    if magic != MAGIC or command != OUTBOUND or length != len(data) - HEADER.size or length > MAX_PAYLOAD:
        return None
    return socket_id, (socket.inet_ntoa(ip), port), data[HEADER.size:]


def run(bind_ip, dante_ip, port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    sock.bind((bind_ip, port))
    sock.settimeout(1)
    # (Dante egress IP, Dante egress port, local socket ID) -> last target/time.
    routes = {}
    counters = collections.Counter()
    last_report = time.monotonic()
    last_counts = None
    print("UDP relay listening on {}:{}".format(bind_ip, port), flush=True)
    while True:
        now = time.monotonic()
        if now - last_report >= 60:
            routes = {key: value for key, value in routes.items() if now - value[1] < ROUTE_TTL}
            counts = (len(routes), counters["outbound"], counters["inbound"], counters["unknown"])
            if counts != last_counts:
                print("routes={} outbound={} inbound={} unknown={}".format(*counts), flush=True)
                last_counts = counts
            last_report = now
        try:
            data, sender = sock.recvfrom(MAX_PAYLOAD + HEADER.size + 1)
        except socket.timeout:
            continue
        if sender[0] == dante_ip and data.startswith(MAGIC):
            parsed = parse_frame(data)
            if parsed is None:
                counters["invalid"] += 1
                continue
            socket_id, target, payload = parsed
            if target == (bind_ip, port) or target[1] == 0:
                counters["invalid"] += 1
                continue
            routes[(sender[0], sender[1], socket_id)] = (target, now)
            sock.sendto(payload, target)
            counters["outbound"] += 1
            continue

        # A peer can initiate towards this fixed public port. Prefer routes
        # that previously sent to that exact endpoint, then the same IP, then
        # fan out to the small number of active sockets of this private user.
        active = [(key, value[0]) for key, value in routes.items() if now - value[1] < ROUTE_TTL]
        matches = [key for key, target in active if target == sender]
        if not matches:
            matches = [key for key, target in active if target[0] == sender[0]]
        if not matches:
            matches = [key for key, _ in active]
        if not matches:
            counters["unknown"] += 1
            continue
        for dante_addr, dante_port, socket_id in matches[:8]:
            sock.sendto(make_frame(INBOUND, socket_id, sender, data), (dante_addr, dante_port))
        counters["inbound"] += 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", default="10.0.8.10")
    parser.add_argument("--dante-ip", default="10.0.8.10")
    parser.add_argument("--port", type=int, default=10800)
    args = parser.parse_args()
    run(args.bind, args.dante_ip, args.port)
