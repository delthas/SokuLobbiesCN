"""Durable registration metadata and at-most-once Konni submission ledger.

The HTTP outcome can be unknown. Such a submission is reconciled, never retried
automatically: Konni has no documented idempotency key.
"""
import json
import sqlite3
import threading
import time


class PublicationStore:
    def __init__(self, path=":memory:"):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS records(kind TEXT, key TEXT, body TEXT, PRIMARY KEY(kind,key))")
        self.db.commit()

    def get(self, kind, key):
        with self.lock:
            row = self.db.execute("SELECT body FROM records WHERE kind=? AND key=?", (kind, key)).fetchone()
            return json.loads(row[0]) if row else None

    def put(self, kind, key, body):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO records VALUES(?,?,?)", (kind, key, json.dumps(body, ensure_ascii=False)))
            self.db.commit()

    def claim(self, key, body):
        with self.lock:
            cursor = self.db.execute("INSERT OR IGNORE INTO records VALUES('publish',?,?)", (key, json.dumps(body, ensure_ascii=False)))
            self.db.commit()
            return cursor.rowcount == 1

    def native_id(self, key):
        with self.lock:
            existing = self.get("flow", key)
            if existing:
                return existing["native_id"]
            counter = self.get("counter", "native") or {"value": 0}
            counter["value"] += 1
            self.put("counter", "native", counter)
            self.put("flow", key, {"native_id": counter["value"]})
            return counter["value"]

    def save_host(self, host, port, data):
        self.put("host", json.dumps([host, port]), dict(data, received=time.time()))

    def remember_flow(self, key, metadata):
        with self.lock:
            flow = self.get("flow", key) or {}
            if flow.get("metadata") != metadata:
                flow["metadata"] = metadata
                self.put("flow", key, flow)

    def find_host(self, endpoints):
        for host, port in endpoints:
            value = self.get("host", json.dumps([host, port]))
            if value and 0 <= time.time() - value["received"] < 7200:
                return value
        return {}

    def close(self):
        with self.lock:
            self.db.close()
