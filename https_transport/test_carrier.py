"""Integration tests: only temporary credentials and loopback sockets."""
import http.client
from pathlib import Path
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

import carrier

APP = str(Path(__file__).with_name("carrier.py"))
HOST = "127.0.0.1"
HEADERS = {"Content-Type": carrier.MEDIA}


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        self.server.received.append(data)
        if data == b"silence":
            return
        if data == b"oversize":
            data = b"x" * (carrier.LIMIT + 1)
        sock.sendto(data, self.client_address)


def certificate(directory, name, purpose):
    cert = str(Path(directory, name + ".pem"))
    key = str(Path(directory, name + ".key"))
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "ec", "-nodes", "-days", "1",
        "-pkeyopt", "ec_paramgen_curve:P-256", "-subj", f"/CN={name}",
        "-addext", "basicConstraints=critical,CA:FALSE",
        "-addext", "subjectAltName=IP:127.0.0.1",
        "-addext", f"extendedKeyUsage={purpose}", "-out", cert, "-keyout", key,
    ], check=True, capture_output=True)
    return cert, key


class TestHTTPS(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.server, key = certificate(temp.name, "server", "serverAuth")
        cls.client, cls.key = certificate(temp.name, "client", "clientAuth")
        cls.other, cls.other_key = certificate(temp.name, "other", "clientAuth")
        cls.udp = socketserver.UDPServer((HOST, 0), Echo)
        cls.udp.received = []
        cls.addClassCleanup(cls.udp.server_close)
        threading.Thread(target=cls.udp.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.udp.shutdown)
        cls.svc = carrier.Server((HOST, 0), cls.udp.server_address[1],
                                 cls.server, key, cls.client)
        cls.port = cls.svc.server_port
        cls.addClassCleanup(cls.svc.server_close)
        threading.Thread(target=cls.svc.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.svc.shutdown)
        cls.auth = carrier.tls_context(ssl.PROTOCOL_TLS_CLIENT, cls.client,
                                       cls.key, cls.server)
        cls.guest = ssl.create_default_context(cafile=cls.server)
        cls.guest.set_alpn_protocols(["http/1.1"])
        cls.server_key = key

    def setUp(self):
        self.udp.received.clear()

    def connect(self, context):
        conn = http.client.HTTPSConnection(HOST, self.port, context=context, timeout=3)
        self.addCleanup(conn.close)
        return conn

    def test_homepage_and_tls(self):
        conn = self.connect(self.guest)
        conn.connect()
        self.assertEqual(conn.sock.version(), "TLSv1.3")
        self.assertEqual(conn.sock.selected_alpn_protocol(), "http/1.1")
        conn.request("GET", "/")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertIn(b"UDP lab", resp.read())
        self.assertFalse(self.udp.received)

    def test_cli_roundtrip(self):
        command = [sys.executable, APP, "serve", "--port", "0",
                   "--cert", self.server, "--key", self.server_key,
                   "--client-cert", self.client,
                   "--udp-port", str(self.udp.server_address[1])]
        with subprocess.Popen(command, stdout=subprocess.PIPE) as proc:
            try:
                line = proc.stdout.readline()
                self.assertIn(b"HTTPS listening", line)
                port = line.strip().split(b":")[-1].decode("ascii")
                result = subprocess.run([
                    sys.executable, APP, "send", "--port", port,
                    "--cert", self.client, "--key", self.key,
                    "--server-ca", self.server,
                ], input=b"\xff\x00hello", capture_output=True, timeout=5, check=True)
                self.assertEqual(result.stdout, b"\xff\x00hello")
                self.assertEqual(self.udp.received, [result.stdout])
            finally:
                proc.terminate()
                proc.wait(timeout=3)

    def test_request_limits(self):
        for data in (b"z", b"x" * carrier.LIMIT):
            self.assertEqual(carrier.exchange(HOST, self.port, self.auth, data), data)
        for data in (b"", b"x" * (carrier.LIMIT + 1)):
            with self.assertRaises(ValueError):
                carrier.exchange(HOST, self.port, self.auth, data)
        self.assertEqual(list(map(len, self.udp.received)), [1, carrier.LIMIT])

    def test_no_certificate(self):
        conn = self.connect(self.guest)
        conn.request("POST", "/datagram", b"x", HEADERS)
        self.assertEqual(conn.getresponse().status, 403)
        self.assertFalse(self.udp.received)

    def test_untrusted_client(self):
        bad = carrier.tls_context(ssl.PROTOCOL_TLS_CLIENT, self.other,
                                  self.other_key, self.server)
        with self.assertRaises((ssl.SSLError, ConnectionError)):
            carrier.exchange(HOST, self.port, bad, b"x")
        self.assertFalse(self.udp.received)

    def test_hostname_verification(self):
        with self.assertRaises(ssl.SSLCertVerificationError):
            carrier.exchange("localhost", self.port, self.auth, b"x")
        self.assertFalse(self.udp.received)

    def test_untrusted_server(self):
        bad = carrier.tls_context(ssl.PROTOCOL_TLS_CLIENT, self.client,
                                  self.key, self.other)
        with self.assertRaises(ssl.SSLCertVerificationError):
            carrier.exchange(HOST, self.port, bad, b"x")
        self.assertFalse(self.udp.received)

    def test_malformed_requests(self):
        for path, headers, status in [
            ("/datagram?target=elsewhere", HEADERS, 404),
            ("/datagram", {"Content-Type": "text/plain"}, 415),
            ("/datagram", dict(HEADERS, **{"Content-Length": "0"}), 400),
            ("/datagram", dict(HEADERS, **{"Content-Length": "1201"}), 413),
            ("/datagram", dict(HEADERS, **{"Transfer-Encoding": "chunked"}), 400),
            ("/datagram", dict(HEADERS, Expect="100-continue"), 417),
        ]:
            with self.subTest(path=path, headers=headers):
                conn = self.connect(self.auth)
                conn.request("POST", path, b"x", headers)
                self.assertEqual(conn.getresponse().status, status)
        conn = self.connect(self.auth)
        conn.putrequest("POST", "/datagram")
        conn.putheader("Content-Type", carrier.MEDIA)
        conn.putheader("Content-Length", "1")
        conn.putheader("Content-Length", "1")
        conn.endheaders(b"x")
        self.assertEqual(conn.getresponse().status, 400)
        self.assertFalse(self.udp.received)

    def test_upstream_errors(self):
        for payload, status in [(b"silence", 504), (b"oversize", 502)]:
            with self.assertRaisesRegex(ValueError, f"HTTP {status}"):
                carrier.exchange(HOST, self.port, self.auth, payload)
        self.assertEqual(self.udp.received, [b"silence", b"oversize"])


if __name__ == "__main__":
    unittest.main()
