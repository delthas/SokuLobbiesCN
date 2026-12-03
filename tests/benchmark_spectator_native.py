"""Isolated equal-workload CPU/RSS comparison. Never connects to a real lobby.

python3 tests/benchmark_spectator_native.py --core /path/SokuSpectatorCore
"""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time

from spectator_live_lab import NativeGame, GUID, fetch, watch
from test_spectator_hub import free_udp_range, free_udp_port


def cpu(pid):
    fields = Path("/proc/{}/stat".format(pid)).read_text().rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def rss(pid):
    return int(Path("/proc/{}/statm".format(pid)).read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")


def run(args, engine):
    root = Path(__file__).resolve().parents[1]
    processes, natives, alive = [], [], threading.Event()
    alive.set()
    with tempfile.TemporaryDirectory(prefix="soku-benchmark-") as folder, tempfile.TemporaryFile() as output:
        try:
            first, control = free_udp_range(args.games * 8), free_udp_port()
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                http = s.getsockname()[1]
            if engine == "native":
                ipc = folder + "/core.sock"
                processes.append(subprocess.Popen([args.core, "--ipc", ipc, "--public-ip", "127.0.0.1",
                    "--bind", "127.0.0.1", "--first-port", str(first), "--last-port", str(first+args.games*8-1),
                    "--allow-private-targets"], stdout=output, stderr=output))
                command = ["python3", "-u", str(root / "src/Server/spectator_native_control.py"),
                    "--ipc", ipc, "--public-ip", "127.0.0.1", "--http-port", str(http),
                    "--control-port", str(control), "--allow-private-targets"]
            else:
                command = ["python3", "-u", str(root / "src/Server/spectator_test_hub.py"),
                    "--public-ip", "127.0.0.1", "--http-port", str(http), "--control-port", str(control),
                    "--first-port", str(first), "--last-port", str(first+args.games*8-1),
                    "--no-konni", "--verify-spectating", "--allow-private-targets"]
            processes.append(subprocess.Popen(command, stdout=output, stderr=output))
            for i in range(args.games):
                natives.append(NativeGame(free_udp_range(2), "SLTESTBenchH{}".format(i), "SLTESTBenchC{}".format(i), giuroll_heartbeat=True))
            snapshot = json.dumps(dict(lobby=6011, instance=1, games=[dict(machine=i, generation=1,
                host="127.0.0.1", port=n.port, host_name=n.host, client_name=n.client,
                game_id=GUID.hex()) for i, n in enumerate(natives)])).encode()
            def publish():
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    while alive.is_set():
                        s.sendto(snapshot, ("127.0.0.1", control))
                        time.sleep(.5)
            producer = threading.Thread(target=publish, daemon=True)
            producer.start()
            deadline, entries = time.monotonic()+30, []
            while time.monotonic()<deadline:
                if any(p.poll() is not None for p in processes):
                    raise RuntimeError("benchmark service exited")
                try:
                    entries = [e for e in fetch("http://127.0.0.1:{}/games".format(http)) if e.get("started")]
                    if len(entries)==args.games:
                        break
                except OSError:
                    pass
                time.sleep(.2)
            if len(entries)!=args.games:
                raise RuntimeError("benchmark discovery timeout: {}".format(len(entries)))
            endpoints = [("127.0.0.1", int(e["ip"].rsplit(":", 1)[1])) for e in entries]
            with concurrent.futures.ThreadPoolExecutor(max_workers=args.games*args.viewers) as pool:
                futures = [pool.submit(watch, ep, GUID, "127.0.0.1", args.seconds+3)
                           for ep in endpoints for _ in range(args.viewers)]
                time.sleep(1)
                before = {p.pid: cpu(p.pid) for p in processes}
                started = time.monotonic()
                time.sleep(args.seconds)
                elapsed = time.monotonic()-started
                usage = {p.pid: round(100*(cpu(p.pid)-before[p.pid])/elapsed, 3) for p in processes}
                memory = {p.pid: rss(p.pid) for p in processes}
                results = [future.result() for future in futures]
            return dict(engine=engine, games=args.games, viewers_per_game=args.viewers,
                        measured_seconds=round(elapsed, 3), cpu_percent_single_core=sum(usage.values()),
                        cpu_per_process=usage, rss_bytes=sum(memory.values()), rss_per_process=memory,
                        successful_watchers=len(results), total_replays=sum(r["replays"] for r in results))
        finally:
            alive.clear()
            # Terminate the control plane first, then the core, before deleting
            # private temporary IPC paths. No pkill or broad port-based cleanup.
            for process in reversed(processes):
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(3)
            for native in natives:
                native.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--core", required=True)
    parser.add_argument("--games", type=int, default=6)
    parser.add_argument("--viewers", type=int, default=2)
    parser.add_argument("--seconds", type=int, default=8)
    args = parser.parse_args()
    if not 1 <= args.games <= 16 or not 1 <= args.viewers <= 3 or not 2 <= args.seconds <= 60:
        parser.error("bounded lab: games 1..16, viewers 1..3, seconds 2..60")
    for engine in ("python", "native"):
        print("BENCHMARK_RESULT " + json.dumps(run(args, engine)), flush=True)
