"""End-to-end native test lobby check; no registrations to public Konni."""
import argparse
import concurrent.futures
import json
import struct
import time
import urllib.request

from spectator_live_lab import NativeGame, LobbyClient, GUID, fetch, watch


def run(args):
    next_registration = 0
    for cycle in range(args.cycles):
        time.sleep(max(0, next_registration - time.monotonic()))
        prefix = "SLTESTCPP{}{}".format(int(time.time()) % 100000, cycle)
        native = NativeGame(args.native_port, prefix + "H", prefix + "C", giuroll_heartbeat=True)
        clients = []
        try:
            clients.append(LobbyClient(args.lobby_port, native.host, 1, args.native_port, args.public_ip))
            clients.append(LobbyClient(args.lobby_port, native.client, 0))
            request = urllib.request.Request(args.hub_url, method="PUT", data=json.dumps(dict(
                host=args.public_ip, port=args.native_port, profile_name=native.host,
                message="SLTEST C++ spectator core | casual")).encode(), headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer a4e9c701d83b4f2695ac7e1d0b38f642"})
            with urllib.request.urlopen(request, timeout=5) as response:
                if response.getcode() != 200:
                    raise RuntimeError("test hosting PUT refused")
            next_registration = time.monotonic() + 15.1
            for client in clients:
                client.send(b"\x07" + struct.pack("<I", 0))
            deadline, entry = time.monotonic()+20, None
            while time.monotonic()<deadline:
                entry = next((e for e in fetch(args.hub_url) if e.get("started") and e.get("host_name")==native.host), None)
                if entry:
                    break
                time.sleep(.25)
            if entry is None:
                raise RuntimeError("test match never became verified/listed")
            endpoint = (args.public_ip, int(entry["ip"].rsplit(":", 1)[1]))
            if args.hold_seconds:
                print("NATIVE_EXTERNAL_READY " + json.dumps(entry), flush=True)
                time.sleep(args.hold_seconds)
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: watch(endpoint, GUID, args.public_ip, args.watch_duration), range(2)))
            results.append(watch(endpoint, GUID, args.public_ip, args.watch_duration))
            print("NATIVE_LOBBY_RESULT " + json.dumps(dict(cycle=cycle, entry=entry, watchers=results)), flush=True)
        finally:
            for client in reversed(clients):
                client.close()
            native.close()
        deadline = time.monotonic()+15
        while time.monotonic()<deadline:
            if not any(e.get("host_name")==native.host and e.get("started") for e in fetch(args.hub_url)):
                break
            time.sleep(.5)
        else:
            raise RuntimeError("ended test match retained in public list")
        time.sleep(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--lobby-port", type=int, default=6011)
    parser.add_argument("--hub-url", default="http://127.0.0.1:5504/games")
    parser.add_argument("--public-ip", default="43.136.23.115")
    parser.add_argument("--native-port", type=int, default=5701)
    parser.add_argument("--cycles", type=int, default=2)
    parser.add_argument("--watch-duration", type=int, default=3)
    parser.add_argument("--hold-seconds", type=int, default=0)
    args = parser.parse_args()
    if (args.lobby_port != 6011 or ":5504/" not in args.hub_url or not 1 <= args.cycles <= 3 or
            not 0 <= args.hold_seconds <= 60):
        parser.error("this runner is restricted to the 6011/5504 test environment")
    run(args)
