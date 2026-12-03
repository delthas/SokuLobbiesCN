import base64
import importlib.util
from pathlib import Path
import socket
import threading
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('ratings_proxy',Path(__file__).resolve().parents[1]/'src/Server/ratings_connect_proxy.py')
proxy=importlib.util.module_from_spec(spec);spec.loader.exec_module(proxy)


class RatingsProxyTests(unittest.TestCase):
    def setUp(self):
        self.token='test-token-'+'a'*40
        self.server=proxy.ProxyServer(('127.0.0.1',0),self.token)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, target, authenticated):
        conn=socket.create_connection(self.server.server_address,timeout=2)
        self.addCleanup(conn.close)
        auth='Proxy-Authorization: '+self.server.authorization+'\r\n' if authenticated else ''
        conn.sendall(('CONNECT '+target+' HTTP/1.1\r\nHost: '+target+'\r\n'+auth+'\r\n').encode())
        return conn.recv(4096)

    def test_arbitrary_targets_are_not_open_proxy(self):
        for target in ('example.com:443','127.0.0.1:22','soku.cleista.cc:80','soku.cleista.cc:443@127.0.0.1:22'):
            with patch.object(proxy.socket,'getaddrinfo') as dns:
                # Connect the test client before mocking DNS.
                conn=socket.socket();conn.settimeout(2);conn.connect(self.server.server_address)
                self.addCleanup(conn.close)
                conn.sendall(('CONNECT '+target+' HTTP/1.1\r\n\r\n').encode())
                self.assertIn(b'403',conn.recv(4096).split(b'\r\n')[0])
                dns.assert_not_called()

    def test_authentication_required_before_upstream_connection(self):
        self.assertIn(b'407',self.request(proxy.AUTHORITY,False).split(b'\r\n')[0])

    def test_concurrency_and_rate_limits(self):
        self.assertTrue(all(self.server.admit('test') for _ in range(4)))
        self.assertFalse(self.server.admit('test'))
        for _ in range(4):self.server.finished('test')
        self.assertTrue(all(self.server.admit('test') for _ in range(4)))
        for _ in range(4):self.server.finished('test')
        self.assertFalse(self.server.admit('test'))

    def test_dns_private_address_is_rejected(self):
        conn=socket.socket();conn.settimeout(2);conn.connect(self.server.server_address)
        self.addCleanup(conn.close)
        with patch.object(proxy.socket,'getaddrinfo',return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,'',('127.0.0.1',443))]):
            conn.sendall(('CONNECT '+proxy.AUTHORITY+' HTTP/1.1\r\nProxy-Authorization: '+self.server.authorization+'\r\n\r\n').encode())
            self.assertIn(b'502',conn.recv(4096).split(b'\r\n')[0])


if __name__=='__main__':unittest.main()
