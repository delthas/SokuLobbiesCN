"""Bounded authenticated CONNECT relay for the fixed ratings origin only."""
import argparse
import base64
import collections
import hmac
import http.client
import ipaddress
import select
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ORIGIN = "soku.cleista.cc"
AUTHORITY = ORIGIN + ":443"


class ProxyServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address, token):
        self.authorization = "Basic " + base64.b64encode(("soku:" + token).encode()).decode()
        self.slots = threading.BoundedSemaphore(48)
        self.gate = threading.Lock()
        self.clients = collections.OrderedDict()
        super().__init__(address, ProxyHandler)

    def process_request(self, request, address):
        if not self.slots.acquire(False):
            request.close()
            return
        try:
            super().process_request(request, address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def admit(self, ip):
        with self.gate:
            now = time.monotonic()
            count, tokens, last = self.clients.pop(ip, (0, 8., now))
            tokens = min(8., tokens + (now-last)*.5)
            accepted = count < 4 and tokens >= 1
            self.clients[ip] = (count + int(accepted), tokens-int(accepted), now)
            if len(self.clients) > 4096:
                stale = next((key for key, value in self.clients.items() if not value[0]), None)
                if stale is not None:
                    del self.clients[stale]
            return accepted

    def finished(self, ip):
        with self.gate:
            count, tokens, last = self.clients[ip]
            self.clients[ip] = (max(0,count-1), tokens, last)


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    timeout = 8

    def handle_one_request(self):
        self.requestline, self.request_version, self.command = "", "HTTP/1.0", ""
        try:
            super().handle_one_request()
        except http.client.LineTooLong:
            self.send_error(431, "Proxy headers too large")
            self.close_connection = True

    def setup(self):
        super().setup()
        original = self.rfile
        class HeaderReader:
            used = 0
            def readline(inner, size=-1):
                line = original.readline(min(size if size >= 0 else 8193, 8193))
                inner.used += len(line)
                if len(line) > 8192 or inner.used > 16384:
                    raise http.client.LineTooLong("proxy headers")
                return line
            def close(inner):
                original.close()
        self.rfile = HeaderReader()

    def log_message(self, fmt, *args):
        # Never log proxy credentials, tunneled bodies or player names.
        pass

    def do_CONNECT(self):
        if self.path != AUTHORITY:
            self.send_error(403, "Destination not allowed")
            return
        if not hmac.compare_digest(self.headers.get("Proxy-Authorization", ""), self.server.authorization):
            self.send_response(407)
            self.send_header("Proxy-Authenticate", 'Basic realm="SokuRatings"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        ip = self.client_address[0]
        if not self.server.admit(ip):
            self.send_error(429, "Relay busy")
            return
        upstream = None
        established = False
        try:
            addresses = socket.getaddrinfo(ORIGIN, 443, socket.AF_INET, socket.SOCK_STREAM)
            for item in addresses[:4]:
                if not ipaddress.ip_address(item[4][0]).is_global:
                    continue
                try:
                    upstream = socket.create_connection(item[4], timeout=4)
                    break
                except OSError:
                    continue
            if upstream is None:
                raise OSError("Ratings origin unavailable")
            self.send_response(200, "Connection Established")
            self.end_headers()
            self.wfile.flush()
            established = True
            self.connection.settimeout(4)
            upstream.settimeout(4)
            end = time.monotonic()+25
            last = time.monotonic()
            sent = received = 0
            while time.monotonic() < end and time.monotonic()-last < 12:
                readable,_,_=select.select([self.connection,upstream],[],[],1)
                for source in readable:
                    data = source.recv(32768)
                    if not data:
                        return
                    if source is self.connection:
                        sent += len(data)
                        if sent > 128*1024:
                            return
                        upstream.sendall(data)
                    else:
                        received += len(data)
                        if received > 16*1024*1024:
                            return
                        self.connection.sendall(data)
                    last = time.monotonic()
        except OSError:
            if not established:
                self.send_error(502, "Ratings origin unavailable")
        finally:
            if upstream is not None:
                upstream.close()
            self.server.finished(ip)
            self.close_connection = True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=5510)
    parser.add_argument("--token-file", required=True)
    args = parser.parse_args()
    with open(args.token_file, encoding="ascii") as handle:
        token = handle.read().strip()
    if len(token) < 32:
        raise SystemExit("Relay token is missing or too short")
    print("Ratings CONNECT relay listening :{}; destination={}".format(args.port, AUTHORITY), flush=True)
    ProxyServer((args.bind,args.port),token).serve_forever()
