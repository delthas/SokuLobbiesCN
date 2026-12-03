"""Private, acknowledged native match events -> SQLite; never stores UDP replays."""
import argparse
import json
import logging
import os
import socket
import sqlite3
import struct
import time


class Reader:
    def __init__(self, data):
        self.data, self.at = data, 0

    def take(self, n):
        if n < 0 or self.at + n > len(self.data):
            raise ValueError("truncated archive event")
        b = self.data[self.at:self.at+n]
        self.at += n
        return b

    def number(self, n):
        return int.from_bytes(self.take(n), "little")


def parse_match(data):
    r = Reader(data)
    if r.take(2) != b"\x0d\x04":
        raise ValueError("not GAME_MATCH")
    players = []
    for _ in range(2):
        character, skin, deck_id, count = r.take(4)
        if character >= 20 or count > 20:
            raise ValueError("invalid character/deck length")
        cards = [r.number(2) for _ in range(count)]
        r.take(1)  # simultaneous-button setting
        players.append(dict(character=character, skin=skin, cards=cards,
                            sorted_cards=sorted(cards), complete=count == 20))
    tail = r.take(7)
    if r.at != len(data):
        raise ValueError("unexpected GAME_MATCH extension")
    return players, tail[-1]


def profile(raw, lobby_name):
    raw = raw.split(b"\0", 1)[0]
    candidates = {}
    for enc in ("utf-8", "gbk", "cp932"):
        try:
            candidates[enc] = raw.decode(enc)
        except UnicodeDecodeError:
            pass
    chosen = next((v for v in candidates.values() if v == lobby_name), None)
    if chosen is None:
        chosen = next(iter(candidates.values()), raw.decode("utf-8", "replace"))
    return chosen, raw, candidates


class Archive:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=5)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS matches(
            id INTEGER PRIMARY KEY AUTOINCREMENT, boot TEXT NOT NULL, event INTEGER NOT NULL,
            native_id TEXT, generation TEXT, ordinal INTEGER, observed_ms INTEGER,
            flow_key TEXT, lobby INTEGER, host_lobby TEXT, client_lobby TEXT,
            host_profile TEXT, client_profile TEXT, host_raw BLOB, client_raw BLOB,
            host_decodings TEXT, client_decodings TEXT, host_character INTEGER, client_character INTEGER,
            host_cards TEXT, client_cards TEXT, host_sorted TEXT, client_sorted TEXT,
            complete INTEGER, match_id INTEGER, UNIQUE(boot,event));
          CREATE TABLE IF NOT EXISTS cursor(id INTEGER PRIMARY KEY CHECK(id=1), boot TEXT, seq INTEGER);
          CREATE TABLE IF NOT EXISTS gaps(boot TEXT PRIMARY KEY, lost INTEGER);
        ''')

    def cursor(self):
        row = self.db.execute("SELECT boot,seq FROM cursor WHERE id=1").fetchone()
        return (int(row[0]), row[1]) if row else (0, 0)

    def ingest(self, payload, flows):
        r = Reader(payload)
        if r.number(1) != 0:
            raise ValueError("core archive command rejected")
        boot, lost, count = r.number(8), r.number(8), r.number(2)
        records = []
        for _ in range(count):
            e = Reader(r.take(r.number(2)))
            seq, native, generation, ordinal, observed = [e.number(8) for _ in range(5)]
            match, success = e.take(e.number(2)), e.take(e.number(2))
            if e.at != len(e.data) or len(success) < 81:
                raise ValueError("invalid archive event")
            # Preserve malformed event evidence and stop ACK advancement rather than silently discard.
            players, match_id = parse_match(match)
            flow = flows.get(native, {})
            key = flow.get("key", "")
            lobby_names = flow.get("names", ("", ""))
            hp, hr, hd = profile(success[13:45], lobby_names[0])
            cp, cr, cd = profile(success[45:77], lobby_names[1])
            complete = int(all(p["complete"] for p in players) and bool(hr) and bool(cr))
            records.append((str(boot), seq, str(native), str(generation), ordinal, observed,
                key, json.loads(key)[0] if key else None, *lobby_names, hp, cp, hr, cr,
                json.dumps(hd, ensure_ascii=False), json.dumps(cd, ensure_ascii=False),
                players[0]["character"], players[1]["character"],
                json.dumps(players[0]["cards"]), json.dumps(players[1]["cards"]),
                json.dumps(players[0]["sorted_cards"]), json.dumps(players[1]["sorted_cards"]), complete, match_id))
        if r.at != len(payload):
            raise ValueError("trailing archive response")
        with self.db:
            previous = self.db.execute("SELECT lost FROM gaps WHERE boot=?", (str(boot),)).fetchone()
            if lost and (not previous or previous[0] != lost):
                logging.error("Archive event overflow boot=%s lost=%s", boot, lost)
            self.db.execute("INSERT OR REPLACE INTO gaps VALUES(?,?)", (str(boot), lost))
            self.db.executemany("INSERT OR IGNORE INTO matches VALUES(NULL," + ",".join("?"*24) + ")", records)
            old_boot, old_seq = self.cursor()
            seq = max([v[1] for v in records] + [old_seq if old_boot == boot else 0])
            self.db.execute("INSERT OR REPLACE INTO cursor VALUES(1,?,?)", (str(boot), seq))
        return len(records)


def load_flows(path):
    with sqlite3.connect("file:" + path + "?mode=ro", uri=True, timeout=2) as db:
        result = {}
        for key, body in db.execute("SELECT key,body FROM records WHERE kind='flow'"):
            value = json.loads(body)
            result[value["native_id"]] = dict(key=key, names=value.get("metadata", {}).get("lobby_names", ["", ""]))
        return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ipc", required=True)
    p.add_argument("--state-file", required=True)
    p.add_argument("--database", required=True)
    args = p.parse_args()
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    archive = Archive(args.database)
    while True:
        try:
            boot, seq = archive.cursor()
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as s:
                s.settimeout(2)
                s.connect(args.ipc)
                s.sendall(b"\x04" + struct.pack("<QQ", boot, seq))
                data = s.recv(131072)
            # Lookup only when events exist; old flow metadata persists after discovery ends.
            n = archive.ingest(data, load_flows(args.state_file) if len(data) > 19 else {})
            if n:
                logging.info("Archived %s event(s)", n)
        except (OSError, ValueError, sqlite3.Error) as e:
            logging.exception("Archive failed; events NOT acknowledged: %s", e)
        time.sleep(.5)


if __name__ == "__main__":
    main()
